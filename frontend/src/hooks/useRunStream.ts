import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'

import { fetchStreamToken, runStreamUrl } from '../api/endpoints'
import { isRunActive } from '../api/types'
import type { AutomationEvent, AutomationRun } from '../api/types'
import { parseApiDate } from '../lib/format'
import { RunStreamController, lastSequence, mergeEvents } from '../lib/runStream'
import { useAuthStore } from '../stores/authStore'
import { keys } from './queries'

/**
 * - `idle`: the run is not live, nothing to stream.
 * - `scheduled`: the run is queued for later; no connection is held until then.
 * - `paused`: the tab has been hidden for a while, so the connection was released.
 * - `connecting` / `open`: Server-Sent Events are pushing updates.
 * - `reconnecting`: the stream dropped and is being reopened with a fresh token.
 * - `polling`: the stream failed repeatedly (or is unsupported); the caller polls.
 * - `ended`: the server sent `end`; the final state is being refetched.
 */
export type RunStreamState =
  | 'idle' | 'scheduled' | 'paused' | 'connecting' | 'open' | 'reconnecting' | 'polling' | 'ended'

/** How long a tab may stay hidden before its stream is closed (switching tabs briefly keeps it). */
const HIDDEN_GRACE_MS = 15_000
/** A run scheduled further ahead than this is not streamed until shortly before it is due. */
const SCHEDULE_LEAD_MS = 5_000
/** After falling back to polling, try the stream again this much later. */
const STREAM_REVIVE_MS = 60_000

/**
 * True while the page is visible, or hidden for less than `graceMs`.
 *
 * Browsers allow only six HTTP/1.1 connections per host across all tabs, and
 * every live run page holds one for its stream. Releasing the stream of a
 * tab nobody is looking at keeps the rest of the app responsive when several
 * run pages are open.
 */
function usePageVisible(graceMs: number): boolean {
  const [visible, setVisible] = useState(() =>
    typeof document === 'undefined' || document.visibilityState !== 'hidden')

  useEffect(() => {
    if (typeof document === 'undefined') return undefined
    let timer: ReturnType<typeof setTimeout> | null = null
    const onChange = () => {
      if (timer !== null) clearTimeout(timer)
      timer = null
      if (document.visibilityState === 'hidden') {
        timer = setTimeout(() => setVisible(false), graceMs)
      } else {
        setVisible(true)
      }
    }
    document.addEventListener('visibilitychange', onChange)
    return () => {
      document.removeEventListener('visibilitychange', onChange)
      if (timer !== null) clearTimeout(timer)
    }
  }, [graceMs])

  return visible
}

/** True while `run` is queued for a moment more than a few seconds away; flips back on time. */
function useScheduledLater(run: AutomationRun | undefined): boolean {
  const due = run?.status === 'QUEUED' ? parseApiDate(run.scheduled_for) : Number.NaN
  const [checkedAt, setCheckedAt] = useState(() => Date.now())

  useEffect(() => {
    if (Number.isNaN(due)) return undefined
    const waitMs = due - SCHEDULE_LEAD_MS - Date.now()
    if (waitMs <= 0) return undefined
    // setTimeout overflows past ~24.8 days; re-check at least daily.
    const timer = setTimeout(() => setCheckedAt(Date.now()), Math.min(waitMs, 86_400_000))
    return () => clearTimeout(timer)
  }, [due, checkedAt])

  return !Number.isNaN(due) && due - SCHEDULE_LEAD_MS > Date.now()
}

/**
 * Subscribe to `/api/runs/{id}/stream` while a run is live and write what
 * arrives straight into the TanStack Query cache, so every component that
 * reads the run or its events re-renders without polling.
 *
 * - Authenticates with a short-lived stream token, never the session token.
 * - Resumes after the last cached event (`after`), so opening the page or
 *   reconnecting does not replay history the REST query already loaded.
 *   Wait for that first load (`eventsReady`) so the two do not overlap.
 * - `log` events are buffered and written once per animation frame,
 *   deduplicated by sequence; `run` replaces the cached run.
 * - On a drop it fetches a fresh token and reopens (3 attempts, backoff),
 *   then reports `polling` so the caller falls back to its 1 s poll, and
 *   tries the stream again a minute later.
 * - Closes on `end`, on unmount, when the tab stays hidden, and does not
 *   connect at all for a run scheduled later.
 */
export function useRunStream(
  run: AutomationRun | undefined,
  eventsReady: boolean,
): RunStreamState {
  const queryClient = useQueryClient()
  const signedIn = useAuthStore((state) => Boolean(state.token))
  const [state, setState] = useState<RunStreamState>('idle')
  const [revival, setRevival] = useState(0)
  const visible = usePageVisible(HIDDEN_GRACE_MS)
  const later = useScheduledLater(run)

  const runId = run?.id
  const live = isRunActive(run?.status)

  useEffect(() => {
    if (!runId || !live) {
      setState('idle')
      return undefined
    }
    if (later) {
      setState('scheduled')
      return undefined
    }
    if (!visible) {
      setState('paused')
      return undefined
    }
    if (!signedIn || typeof EventSource === 'undefined') {
      setState('polling')
      return undefined
    }
    if (!eventsReady) {
      setState('connecting')
      return undefined
    }

    const eventsKey = keys.events(runId)
    let buffer: AutomationEvent[] = []
    let cancelScheduled: (() => void) | null = null
    let revive: ReturnType<typeof setTimeout> | null = null

    /** Write every buffered event in one cache update. */
    const flush = () => {
      cancelScheduled = null
      if (buffer.length === 0) return
      const incoming = buffer
      buffer = []
      const current = queryClient.getQueryData<AutomationEvent[]>(eventsKey)
      const merged = mergeEvents(current, incoming)
      if (merged !== current) queryClient.setQueryData(eventsKey, merged)
    }
    /** At most one cache write per frame, however many events arrive. */
    const scheduleFlush = () => {
      if (cancelScheduled) return
      if (typeof requestAnimationFrame === 'function') {
        const frame = requestAnimationFrame(flush)
        cancelScheduled = () => cancelAnimationFrame(frame)
      } else {
        const timer = setTimeout(flush, 16)
        cancelScheduled = () => clearTimeout(timer)
      }
    }
    const flushNow = () => {
      cancelScheduled?.()
      flush()
    }

    /** The run is over: pull the authoritative final state (batch status moves too). */
    const refreshFinalState = () => {
      void queryClient.invalidateQueries({ queryKey: keys.run(runId) })
      void queryClient.invalidateQueries({ queryKey: eventsKey })
      void queryClient.invalidateQueries({ queryKey: keys.metrics(runId) })
      void queryClient.invalidateQueries({ queryKey: ['batch'] })
      void queryClient.invalidateQueries({ queryKey: ['runs'] })
    }

    const controller = new RunStreamController({
      runId,
      fetchToken: async (id) => (await fetchStreamToken(id)).token,
      url: runStreamUrl,
      lastSequence: () => {
        flushNow()
        return lastSequence(queryClient.getQueryData<AutomationEvent[]>(eventsKey))
      },
      open: (url) => new EventSource(url),
      onState: (next) => {
        if (next === 'closed') return
        setState(next)
        // Polling is a fallback, not a verdict: give the stream another
        // chance later (a restarted server or proxy usually recovers).
        if (next === 'polling') revive = setTimeout(() => setRevival((n) => n + 1), STREAM_REVIVE_MS)
      },
      onRun: (next) => queryClient.setQueryData(keys.run(runId), next),
      onEvent: (event) => {
        buffer.push(event)
        scheduleFlush()
      },
      onEnd: () => {
        flushNow()
        refreshFinalState()
      },
    })
    controller.start()

    return () => {
      controller.stop()
      if (revive !== null) clearTimeout(revive)
      flushNow()
    }
  }, [runId, live, later, visible, signedIn, eventsReady, revival, queryClient])

  return state
}
