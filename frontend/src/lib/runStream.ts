import type { AutomationEvent, AutomationRun } from '../api/types'

/* ------------------------------------------------------------ event cache */

/** Highest event sequence in an ascending list (0 when empty). */
export function lastSequence(events: readonly AutomationEvent[] | undefined): number {
  return events && events.length > 0 ? events[events.length - 1].sequence : 0
}

function hasSequence(events: readonly AutomationEvent[], sequence: number): boolean {
  let low = 0
  let high = events.length - 1
  while (low <= high) {
    const middle = (low + high) >> 1
    const value = events[middle].sequence
    if (value === sequence) return true
    if (value < sequence) low = middle + 1
    else high = middle - 1
  }
  return false
}

/**
 * Merge newly received events into the cached, sequence-ordered list.
 *
 * Events are deduplicated by `sequence`, so a replayed stream or an
 * overlapping poll is harmless. When nothing is new the *same* array is
 * returned, so React Query sees no change and nothing re-renders. The common
 * case (new events after the last cached one) is an append; only events
 * that arrive out of order pay for a sort.
 */
export function mergeEvents(
  current: AutomationEvent[] | undefined,
  incoming: readonly AutomationEvent[],
): AutomationEvent[] {
  const base = current ?? []
  if (incoming.length === 0) return base

  const appended: AutomationEvent[] = []
  const late: AutomationEvent[] = []
  let last = base.length > 0 ? base[base.length - 1].sequence : Number.NEGATIVE_INFINITY
  for (const event of incoming) {
    if (event.sequence > last) {
      appended.push(event)
      last = event.sequence
    } else if (!hasSequence(base, event.sequence) && !hasSequence(appended, event.sequence)
      && !late.some((other) => other.sequence === event.sequence)) {
      late.push(event)
    }
  }
  if (late.length === 0) return appended.length > 0 ? base.concat(appended) : base
  return [...base, ...appended, ...late].sort((a, b) => a.sequence - b.sequence)
}

/**
 * One incremental poll of the event log: ask only for events after the last
 * cached sequence, then merge them into the cache *as it is when the
 * response arrives*. The live stream may have written newer events while the
 * request was in flight; merging into the earlier snapshot would drop them.
 */
export async function pollNewEvents(
  readCache: () => AutomationEvent[] | undefined,
  fetchAfter: (after: number) => Promise<AutomationEvent[]>,
): Promise<AutomationEvent[]> {
  const fetched = await fetchAfter(lastSequence(readCache()))
  return mergeEvents(readCache(), fetched)
}

/* ---------------------------------------------------------- stream client */

/** The part of the DOM EventSource the controller uses (a fake in tests). */
export interface EventSourceLike {
  onopen: ((event: Event) => unknown) | null
  onerror: ((event: Event) => unknown) | null
  addEventListener(type: string, listener: (event: MessageEvent) => void): void
  close(): void
}

/**
 * - `connecting` / `open`: Server-Sent Events are pushing updates.
 * - `reconnecting`: the stream dropped; a fresh token is being fetched.
 * - `polling`: the stream failed `maxAttempts` times in a row; the caller polls.
 * - `ended`: the server sent `end`.
 * - `closed`: the caller stopped the controller.
 */
export type StreamConnectionState =
  | 'connecting' | 'open' | 'reconnecting' | 'polling' | 'ended' | 'closed'

export interface RunStreamOptions {
  runId: number
  /** A fresh short-lived stream token (POST /runs/{id}/stream-token). */
  fetchToken: (runId: number) => Promise<string>
  /** Builds the stream URL; `after` is the last sequence the caller holds. */
  url: (runId: number, token: string, after: number) => string
  /** Highest event sequence the caller already holds; read on every (re)connect. */
  lastSequence: () => number
  open: (url: string) => EventSourceLike
  onState: (state: StreamConnectionState) => void
  onRun: (run: AutomationRun) => void
  onEvent: (event: AutomationEvent) => void
  /** The server sent `end`: the run is over and every event was delivered. */
  onEnd: () => void
  /** Consecutive failed connections tolerated before falling back to polling. */
  maxAttempts?: number
  /** Delay before reconnect attempt `n` (1-based). Default 1 s, 2 s, 4 s ... */
  backoffMs?: (attempt: number) => number
  setTimer?: (callback: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
}

export const DEFAULT_MAX_ATTEMPTS = 3

export function defaultBackoff(attempt: number): number {
  return Math.min(1000 * 2 ** (attempt - 1), 8000)
}

function parse<T>(message: MessageEvent): T | null {
  try {
    return JSON.parse(String(message.data)) as T
  } catch {
    return null
  }
}

/**
 * One run's live event stream, independent of React.
 *
 * Every connection uses a fresh short-lived token and resumes after the last
 * event the caller holds (`?after=`), so nothing is replayed. When the
 * connection drops, the browser's own reconnect (which would reuse the
 * now-spent token) is cancelled; the controller fetches a new token and
 * reconnects with exponential backoff. After `maxAttempts` consecutive
 * failures it reports `polling` and stops. Any message received resets the
 * failure count, so a long run survives occasional drops.
 */
export class RunStreamController {
  private readonly options: Required<Pick<RunStreamOptions,
    'maxAttempts' | 'backoffMs' | 'setTimer' | 'clearTimer'>> & RunStreamOptions

  private source: EventSourceLike | null = null
  private timer: unknown = null
  private failures = 0
  private stopped = false
  private generation = 0

  constructor(options: RunStreamOptions) {
    this.options = {
      maxAttempts: DEFAULT_MAX_ATTEMPTS,
      backoffMs: defaultBackoff,
      setTimer: (callback, ms) => setTimeout(callback, ms),
      clearTimer: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
      ...options,
    }
  }

  /** Consecutive failed connection attempts so far. */
  get attempts(): number {
    return this.failures
  }

  start(): void {
    this.options.onState('connecting')
    void this.connect()
  }

  /** Close the connection and cancel any pending reconnect. No callback fires afterwards. */
  stop(): void {
    if (this.stopped) return
    this.stopped = true
    this.teardown()
    this.options.onState('closed')
  }

  private teardown(): void {
    this.generation += 1
    if (this.timer !== null) {
      this.options.clearTimer(this.timer)
      this.timer = null
    }
    if (this.source) {
      const source = this.source
      this.source = null
      source.onopen = null
      source.onerror = null
      source.close()
    }
  }

  private async connect(): Promise<void> {
    const generation = ++this.generation
    let token: string
    try {
      token = await this.options.fetchToken(this.options.runId)
    } catch {
      if (!this.stopped && generation === this.generation) this.fail()
      return
    }
    if (this.stopped || generation !== this.generation) return

    const { runId } = this.options
    const source = this.options.open(this.options.url(runId, token, this.options.lastSequence()))
    this.source = source
    const current = () => !this.stopped && this.source === source

    source.onopen = () => {
      if (current()) this.options.onState('open')
    }
    source.onerror = () => {
      if (current()) this.fail()
    }
    source.addEventListener('run', (message) => {
      if (!current()) return
      const run = parse<AutomationRun>(message)
      if (!run) return
      this.failures = 0
      this.options.onRun(run)
    })
    source.addEventListener('log', (message) => {
      if (!current()) return
      const event = parse<AutomationEvent>(message)
      if (!event) return
      this.failures = 0
      this.options.onEvent(event)
    })
    source.addEventListener('end', () => {
      if (!current()) return
      this.stopped = true
      this.teardown()
      this.options.onState('ended')
      this.options.onEnd()
    })
  }

  /** The connection (or the token request) failed: back off and retry, or give up. */
  private fail(): void {
    this.teardown()
    this.failures += 1
    if (this.failures > this.options.maxAttempts) {
      this.stopped = true
      this.options.onState('polling')
      return
    }
    this.options.onState('reconnecting')
    const generation = this.generation
    this.timer = this.options.setTimer(() => {
      this.timer = null
      if (!this.stopped && generation === this.generation) void this.connect()
    }, this.options.backoffMs(this.failures))
  }
}
