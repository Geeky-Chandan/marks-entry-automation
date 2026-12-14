/**
 * Offline-safe outbox for everything the extension reports to the backend.
 *
 * Every run event carries a `client_event_id`, either the caller's (a row
 * outcome fixes its id when the outcome is decided, so a crash between
 * "decided" and "queued" re-queues the same id) or a fresh
 * crypto.randomUUID(). The event is appended to a queue persisted in
 * chrome.storage.local before anything is sent, so a closed browser, a
 * restarted service worker or an unreachable backend loses nothing. An id
 * that is already queued is not queued twice. Run control calls
 * (pause/resume) travel through the same queue, which keeps them ordered
 * after the events that led to them.
 *
 * Each item remembers the backend address it was queued for and is only ever
 * sent there: switching the extension to another backend leaves the old
 * backend's items waiting instead of posting them to an unrelated server.
 *
 * Flushing sends consecutive events of one run as a single
 * `POST /runs/{id}/events {events:[...]}`. The backend ignores a repeated
 * client_event_id, so a replay after a lost response is harmless.
 *
 *   network error / 5xx / 429  -> keep, retry with exponential backoff + jitter
 *   401                        -> keep, wait for the person to sign in again
 *   409 on a run endpoint      -> the run was closed elsewhere (the web app):
 *                                 tell the run controller, set the run's items
 *                                 aside as rejected
 *   other 4xx                  -> set aside as rejected (kept for diagnostics
 *                                 and shown in the side panel), never retried
 * Every reply of the run endpoints carries the run; a finished status there
 * also means the run was closed elsewhere.
 *
 * A chrome.alarms tick (see service-worker.js) calls flush() periodically, so
 * delivery also resumes after the service worker was stopped.
 */
import { api, currentApiBase } from './api.js';

const STORAGE_KEY = 'outbox';
const META_KEY = 'outboxMeta';
const REJECTED_KEY = 'outboxRejected';
const REJECTED_LIMIT = 50;
const BATCH_SIZE = 50;
const BASE_BACKOFF_MS = 500;
const MAX_BACKOFF_MS = 60000;
const FLUSH_DEBOUNCE_MS = 150;

/** Run statuses after which the backend accepts nothing more for a run. */
export const FINISHED_RUN_STATUSES = Object.freeze(['COMPLETED', 'FAILED', 'CANCELLED', 'PARTIAL', 'INTERRUPTED']);

let queue = null; // in-memory mirror of storage
let lock = Promise.resolve();
let flushing = null;
let timer = null;
let onRunClosed = null;

/** Serialize every read-modify-write of the queue. */
function withLock(fn) {
  const run = lock.then(fn);
  lock = run.catch(() => {});
  return run;
}

async function load() {
  if (!queue) {
    const stored = await chrome.storage.local.get([STORAGE_KEY]);
    queue = Array.isArray(stored[STORAGE_KEY]) ? stored[STORAGE_KEY] : [];
  }
  return queue;
}

async function persist() {
  await chrome.storage.local.set({ [STORAGE_KEY]: queue });
}

async function getMeta() {
  const stored = await chrome.storage.local.get([META_KEY]);
  return Object.assign({ attempt: 0, nextAttemptAt: 0, lastError: '', dropped: 0, delivered: 0 }, stored[META_KEY]);
}

async function setMeta(patch) {
  const meta = Object.assign(await getMeta(), patch);
  await chrome.storage.local.set({ [META_KEY]: meta });
  return meta;
}

function schedule(delayMs) {
  clearTimeout(timer);
  timer = setTimeout(() => {
    timer = null;
    flush();
  }, delayMs);
}

/** Items for the backend currently configured (legacy items carry no address). */
function forBase(items, apiBase) {
  return items.filter((op) => !op.apiBase || op.apiBase === apiBase);
}

/**
 * The run controller's hook for "this run was closed elsewhere":
 * `fn(runId, {status, message})`; status is null when only a 409 is known.
 */
export function setRunClosedHandler(fn) {
  onRunClosed = fn;
}

/**
 * Queue one run event. Returns the event as queued (with its client_event_id).
 *
 * @param {number} runId
 * @param {{action: string, status?: string, message?: string, batch_row_id?: number,
 *          duration_ms?: number, attempt?: number, meta?: object, client_event_id?: string}} event
 */
export async function enqueueEvent(runId, event) {
  const body = Object.assign({ status: 'INFO', message: '' }, event);
  if (!body.client_event_id) body.client_event_id = crypto.randomUUID();
  const apiBase = await currentApiBase();
  return withLock(async () => {
    const items = await load();
    if (!items.some((op) => op.id === body.client_event_id)) {
      items.push({ id: body.client_event_id, runId, kind: 'events', body, apiBase, queuedAt: Date.now() });
      await persist();
    }
    schedule(FLUSH_DEBOUNCE_MS);
    return body;
  });
}

/** Queue a run control call (`pause` / `resume`) behind the run's pending events. */
export async function enqueueControl(runId, kind, body) {
  const apiBase = await currentApiBase();
  return withLock(async () => {
    (await load()).push({ id: crypto.randomUUID(), runId, kind, body: body || {}, apiBase, queuedAt: Date.now() });
    await persist();
    schedule(0);
  });
}

/** Take the next request off the head of the queue: a batch of events or one control call. */
function nextBatch(items) {
  const head = items[0];
  if (head.kind !== 'events') {
    return { ops: [head], path: `/api/extension/runs/${head.runId}/${head.kind}`, body: head.body };
  }
  const ops = [];
  for (const op of items) {
    if (op.kind !== 'events' || op.runId !== head.runId || ops.length >= BATCH_SIZE) break;
    ops.push(op);
  }
  return {
    ops,
    path: `/api/extension/runs/${head.runId}/events`,
    body: { events: ops.map((op) => op.body) },
  };
}

function remove(ids) {
  return withLock(async () => {
    const drop = new Set(ids);
    queue = (await load()).filter((op) => !drop.has(op.id));
    await persist();
  });
}

/** Keep what the backend refused, for the side panel and for diagnostics. */
async function reject(ops, reason, status) {
  const stored = await chrome.storage.local.get([REJECTED_KEY]);
  const list = Array.isArray(stored[REJECTED_KEY]) ? stored[REJECTED_KEY] : [];
  ops.forEach((op) => {
    list.push({
      runId: op.runId,
      kind: op.kind,
      action: op.kind === 'events' ? op.body.action : op.kind,
      batchRowId: (op.body && op.body.batch_row_id) || null,
      message: op.body && (op.body.message || op.body.reason) ? String(op.body.message || op.body.reason).slice(0, 200) : '',
      status,
      reason,
      at: Date.now(),
    });
  });
  await chrome.storage.local.set({ [REJECTED_KEY]: list.slice(-REJECTED_LIMIT) });
  await remove(ops.map((op) => op.id));
  const current = await getMeta();
  await setMeta({ dropped: current.dropped + ops.length, lastError: reason });
}

async function runClosed(runId, status, message) {
  if (onRunClosed) {
    try {
      await onRunClosed(runId, { status, message });
    } catch (error) {
      console.warn('Run-closed handler failed', error);
    }
  }
}

async function flushOnce() {
  const meta = await getMeta();
  if (meta.nextAttemptAt > Date.now()) {
    schedule(meta.nextAttemptAt - Date.now());
    return;
  }
  for (;;) {
    const apiBase = await currentApiBase();
    const items = forBase(await withLock(load), apiBase);
    if (!items.length) {
      await setMeta({ attempt: 0, nextAttemptAt: 0, lastError: '' });
      return;
    }
    const { ops, path, body } = nextBatch(items);
    const runId = ops[0].runId;
    let reply;
    try {
      reply = await api(path, { method: 'POST', body });
    } catch (error) {
      if (error.retryable) {
        const attempt = (await getMeta()).attempt + 1;
        const delay =
          Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * 2 ** (attempt - 1)) + Math.floor(Math.random() * 250);
        await setMeta({ attempt, nextAttemptAt: Date.now() + delay, lastError: error.message });
        schedule(delay);
        return;
      }
      if (error.status === 401) {
        await setMeta({ lastError: 'Signed out: events wait until you sign in again.' });
        return;
      }
      if (error.status === 409) {
        // The run is closed on the backend: nothing queued for it will ever be accepted.
        console.warn(`Outbox: run ${runId} was closed on the backend: ${error.message}`);
        const all = forBase(await withLock(load), apiBase).filter((op) => op.runId === runId);
        await reject(all, `Run #${runId} is closed on the backend: ${error.message}`, 409);
        await runClosed(runId, null, error.message);
        continue;
      }
      console.warn(`Outbox rejected ${ops.length} item(s) for run ${runId}: ${error.message}`);
      await reject(ops, error.message, error.status);
      continue;
    }
    await remove(ops.map((op) => op.id));
    const current = await getMeta();
    await setMeta({ attempt: 0, nextAttemptAt: 0, lastError: '', delivered: current.delivered + ops.length });
    if (reply && FINISHED_RUN_STATUSES.includes(reply.status)) {
      await runClosed(runId, reply.status, `Run #${runId} is ${reply.status} on the backend.`);
    }
  }
}

/** Deliver what is queued. Single-flight: concurrent callers share one pass. */
export function flush() {
  if (!flushing) {
    flushing = flushOnce().finally(() => {
      flushing = null;
    });
  }
  return flushing;
}

/** Forget the backoff and try now (sign-in, an explicit "send now", an alarm tick). */
export async function flushNow() {
  await setMeta({ attempt: 0, nextAttemptAt: 0 });
  await flush();
  return stats();
}

/** Items still waiting for the current backend, overall or for one run. */
export async function pendingCount(runId) {
  const items = forBase(await withLock(load), await currentApiBase());
  return runId === undefined ? items.length : items.filter((op) => op.runId === runId).length;
}

/** Drop everything still queued for one run of the current backend (it can never be delivered). */
export async function discardRun(runId, reason) {
  const apiBase = await currentApiBase();
  const ops = forBase(await withLock(load), apiBase).filter((op) => op.runId === runId);
  if (ops.length) await reject(ops, reason, 0);
  return ops.length;
}

export async function stats() {
  const [all, meta, apiBase, stored] = await Promise.all([
    withLock(load),
    getMeta(),
    currentApiBase(),
    chrome.storage.local.get([REJECTED_KEY]),
  ]);
  const pending = forBase(all, apiBase).length;
  const rejected = Array.isArray(stored[REJECTED_KEY]) ? stored[REJECTED_KEY] : [];
  return {
    pending,
    otherBackend: all.length - pending,
    nextAttemptAt: meta.nextAttemptAt || null,
    lastError: meta.lastError,
    delivered: meta.delivered,
    dropped: meta.dropped,
    rejected: rejected.slice(-5),
  };
}
