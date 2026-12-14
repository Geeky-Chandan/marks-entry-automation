import { runStreamUrl } from '../../api/endpoints'
import type { AutomationEvent, AutomationRun } from '../../api/types'
import { assert, deepEqual, describe, equal, test } from '../../test/harness'
import {
  RunStreamController, defaultBackoff, lastSequence, mergeEvents, pollNewEvents,
} from '../runStream'
import type { EventSourceLike, StreamConnectionState } from '../runStream'

function event(sequence: number, extra: Partial<AutomationEvent> = {}): AutomationEvent {
  return {
    id: 1000 + sequence, sequence, batch_row_id: null, action: 'row.fill', status: 'SUCCESS',
    message: '', screenshot: '', created_at: '2026-12-14T10:00:00', duration_ms: 0, attempt: 1,
    meta: null, ...extra,
  }
}

const seqs = (events: AutomationEvent[] | undefined) => (events ?? []).map((item) => item.sequence)

describe('mergeEvents', () => {
  test('appends newer events in order', () => {
    deepEqual(seqs(mergeEvents([event(1), event(2)], [event(3), event(4)])), [1, 2, 3, 4])
  })

  test('returns the same array when a replay brings nothing new', () => {
    const current = [event(1), event(2), event(3)]
    equal(mergeEvents(current, [event(1), event(2), event(3)]), current, 'identity')
    equal(mergeEvents(current, []), current, 'empty batch')
  })

  test('dedupes by sequence, also inside one batch', () => {
    deepEqual(seqs(mergeEvents([event(1)], [event(2), event(2), event(1), event(3)])), [1, 2, 3])
  })

  test('inserts a late event at its place', () => {
    deepEqual(seqs(mergeEvents([event(1), event(3)], [event(2), event(4)])), [1, 2, 3, 4])
  })

  test('starts from an empty cache', () => {
    deepEqual(seqs(mergeEvents(undefined, [event(2), event(1)])), [1, 2])
    equal(lastSequence(undefined), 0)
    equal(lastSequence([event(1), event(7)]), 7)
  })
})

describe('pollNewEvents', () => {
  test('asks only for events after the cache and keeps events the stream added meanwhile', async () => {
    let cache: AutomationEvent[] | undefined = [event(1), event(2)]
    let askedAfter = -1
    const result = await pollNewEvents(() => cache, async (after) => {
      askedAfter = after
      // While the request is in flight the stream delivers sequence 4.
      cache = mergeEvents(cache, [event(3), event(4)])
      return [event(3)]
    })
    equal(askedAfter, 2, 'after cursor')
    deepEqual(seqs(result), [1, 2, 3, 4], 'stream event 4 survives the poll')
  })

  test('first load fetches everything', async () => {
    let askedAfter = -1
    const result = await pollNewEvents(() => undefined, async (after) => {
      askedAfter = after
      return [event(1), event(2)]
    })
    equal(askedAfter, 0)
    deepEqual(seqs(result), [1, 2])
  })
})

describe('runStreamUrl', () => {
  test('carries the stream token and the resume cursor, never the session token', () => {
    const url = runStreamUrl(7, 'st-abc', 42)
    assert(url.startsWith('/api/runs/7/stream?'), url)
    const query = new URLSearchParams(url.split('?')[1])
    equal(query.get('st'), 'st-abc')
    equal(query.get('after'), '42')
    equal(query.get('token'), null)
    equal(new URLSearchParams(runStreamUrl(7, 'x').split('?')[1]).get('after'), null)
  })
})

/* ------------------------------------------------------------ controller */

class FakeSource implements EventSourceLike {
  onopen: ((event: Event) => unknown) | null = null
  onerror: ((event: Event) => unknown) | null = null
  closed = false
  private listeners = new Map<string, ((event: MessageEvent) => void)[]>()

  constructor(readonly url: string) {}

  addEventListener(type: string, listener: (event: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener])
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, data: unknown): void {
    const message = { data: typeof data === 'string' ? data : JSON.stringify(data) } as MessageEvent
    for (const listener of this.listeners.get(type) ?? []) listener(message)
  }

  open(): void {
    this.onopen?.({} as Event)
  }

  error(): void {
    this.onerror?.({} as Event)
  }
}

function harness(options: { tokenFails?: number } = {}) {
  const sources: FakeSource[] = []
  const states: StreamConnectionState[] = []
  const received: AutomationEvent[] = []
  const runs: AutomationRun[] = []
  const timers: { callback: () => void; ms: number; cleared: boolean }[] = []
  let tokens = 0
  let tokenFails = options.tokenFails ?? 0
  let ended = 0
  let cache: AutomationEvent[] = []

  const controller = new RunStreamController({
    runId: 9,
    fetchToken: async () => {
      if (tokenFails > 0) {
        tokenFails -= 1
        throw new Error('token endpoint down')
      }
      tokens += 1
      return `tok-${tokens}`
    },
    url: runStreamUrl,
    lastSequence: () => lastSequence(cache),
    open: (url) => {
      const source = new FakeSource(url)
      sources.push(source)
      return source
    },
    onState: (state) => states.push(state),
    onRun: (run) => runs.push(run),
    onEvent: (item) => {
      received.push(item)
      cache = mergeEvents(cache, [item])
    },
    onEnd: () => {
      ended += 1
    },
    setTimer: (callback, ms) => {
      const timer = { callback, ms, cleared: false }
      timers.push(timer)
      return timer
    },
    clearTimer: (handle) => {
      (handle as { cleared: boolean }).cleared = true
    },
  })

  /** Let the token promise resolve. */
  const settle = async () => {
    for (let i = 0; i < 5; i += 1) await Promise.resolve()
  }
  /** Fire the newest pending reconnect timer. */
  const fireTimer = async () => {
    const timer = timers.filter((item) => !item.cleared).pop()
    assert(timer, 'a reconnect timer is pending')
    timer.cleared = true
    timer.callback()
    await settle()
    return timer.ms
  }
  return {
    controller, sources, states, received, runs, timers, settle, fireTimer,
    get tokens() { return tokens },
    get ended() { return ended },
    setCache: (events: AutomationEvent[]) => { cache = events },
  }
}

const query = (source: FakeSource) => new URLSearchParams(source.url.split('?')[1])

describe('RunStreamController', () => {
  test('connects with a fresh stream token, resuming after the cached events', async () => {
    const h = harness()
    h.setCache([event(1), event(2), event(5)])
    h.controller.start()
    await h.settle()
    equal(h.sources.length, 1)
    equal(query(h.sources[0]).get('st'), 'tok-1')
    equal(query(h.sources[0]).get('after'), '5', 'no replay of cached history')
    h.sources[0].open()
    deepEqual(h.states, ['connecting', 'open'])
  })

  test('delivers run and log messages and closes on end', async () => {
    const h = harness()
    h.controller.start()
    await h.settle()
    const source = h.sources[0]
    source.emit('log', event(1))
    source.emit('log', 'not json')
    source.emit('run', { id: 9, status: 'COMPLETED' })
    source.emit('end', { id: 9, status: 'COMPLETED' })
    deepEqual(seqs(h.received), [1])
    equal(h.runs.length, 1)
    equal(h.ended, 1)
    assert(source.closed, 'closed on end')
    equal(h.states[h.states.length - 1], 'ended')
    source.emit('log', event(2))
    equal(h.received.length, 1, 'nothing delivered after end')
  })

  test('on error: closes the source and reopens with a new token after backoff', async () => {
    const h = harness()
    h.controller.start()
    await h.settle()
    h.sources[0].emit('log', event(1))
    h.sources[0].emit('log', event(2))
    h.sources[0].error()
    assert(h.sources[0].closed, 'the browser must not auto-reconnect with the spent token')
    equal(h.states[h.states.length - 1], 'reconnecting')
    const delay = await h.fireTimer()
    equal(delay, defaultBackoff(1))
    equal(h.sources.length, 2)
    equal(query(h.sources[1]).get('st'), 'tok-2', 'fresh token')
    equal(query(h.sources[1]).get('after'), '2', 'resumes after the last delivered event')
    h.sources[0].emit('log', event(3))
    equal(h.received.length, 2, 'the old connection is ignored')
  })

  test('falls back to polling after three failed reconnects, with growing backoff', async () => {
    const h = harness()
    h.controller.start()
    await h.settle()
    const delays: number[] = []
    for (let attempt = 0; attempt < 3; attempt += 1) {
      h.sources[h.sources.length - 1].error()
      delays.push(await h.fireTimer())
    }
    equal(h.sources.length, 4, 'initial connection plus three attempts')
    h.sources[3].error()
    equal(h.states[h.states.length - 1], 'polling')
    equal(h.timers.filter((timer) => !timer.cleared).length, 0, 'no further reconnect')
    deepEqual(delays, [1000, 2000, 4000])
  })

  test('a failing token request counts as a failed attempt', async () => {
    const h = harness({ tokenFails: 1 })
    h.controller.start()
    await h.settle()
    equal(h.sources.length, 0)
    equal(h.states[h.states.length - 1], 'reconnecting')
    await h.fireTimer()
    equal(h.sources.length, 1)
    equal(query(h.sources[0]).get('st'), 'tok-1')
  })

  test('a delivered message resets the failure count', async () => {
    const h = harness()
    h.controller.start()
    await h.settle()
    for (let drop = 0; drop < 5; drop += 1) {
      h.sources[h.sources.length - 1].emit('log', event(drop + 1))
      h.sources[h.sources.length - 1].error()
      equal(await h.fireTimer(), 1000, `drop ${drop + 1} starts the backoff again`)
    }
    assert(!h.states.includes('polling'), 'occasional drops never give up on the stream')
  })

  test('stop closes the connection and cancels a pending reconnect', async () => {
    const h = harness()
    h.controller.start()
    await h.settle()
    h.sources[0].error()
    h.controller.stop()
    assert(h.timers.every((timer) => timer.cleared), 'reconnect timer cleared')
    equal(h.states[h.states.length - 1], 'closed')
    const before = h.sources.length
    h.timers[0].callback()
    await h.settle()
    equal(h.sources.length, before, 'no connection after stop')
  })

  test('stop while the token request is in flight opens nothing', async () => {
    const h = harness()
    h.controller.start()
    h.controller.stop()
    await h.settle()
    equal(h.sources.length, 0)
  })
})
