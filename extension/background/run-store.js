/**
 * Durable state of the extension's current run.
 *
 * Stored in chrome.storage.local, which the service worker restricts to
 * trusted contexts (extension pages and the worker itself; see
 * settings.restrictStorage), so content scripts cannot read it. Local storage
 * survives service-worker restarts, browser restarts and extension updates;
 * a marker in chrome.storage.session tells the two apart. When the marker is
 * missing the browser (or the extension) restarted under the run: tab ids and
 * page documents are gone, so the run is restored as paused (kind `restart`)
 * and the person resumes it on the sheet.
 *
 * Every change goes through updateRun() or transition(), which serialize
 * writers. transition() is a compare-and-set: it applies a change only while
 * the run is still the same run in one of the expected phases, so a Pause or
 * Cancel can never be overwritten by a fill loop that was mid-step.
 *
 * Row lifecycle (per student):
 *   pending -> typed (value is in the field of document `doc`, not yet saved)
 *           -> saved (Save & Next stored it as a draft, or the portal already
 *                     showed the value on a fresh page load)
 *   pending/typed -> failed (gave up; reported as row.fail)
 * A typed row goes back to pending when its page is lost before saving
 * (session expiry, reload, rejected save); the loop then re-walks the sheet.
 * A row's terminal event is queued when the row settles (saved / failed, or
 * typed on the last page when the sheet is filled), never on typing.
 */

const KEY = 'run';
const SESSION_MARKER = 'runSession';
const LOG_LIMIT = 400;

/** Phases in which the fill loop owns the tab. */
export const ACTIVE_PHASES = Object.freeze(['filling', 'navigating', 'paused']);
/** Phases in which a new run cannot start. */
export const OPEN_PHASES = Object.freeze(['filling', 'navigating', 'paused', 'filled']);
/** Every phase a run can be in. */
export const ALL_PHASES = Object.freeze([...OPEN_PHASES, 'finished']);

let state;
let loading = null;
let lock = Promise.resolve();

function withLock(fn) {
  const run = lock.then(fn);
  lock = run.catch(() => {});
  return run;
}

async function persist(run) {
  await chrome.storage.local.set({ [KEY]: run });
}

async function markSession(runId) {
  await chrome.storage.session.set({ [SESSION_MARKER]: { runId } });
}

/**
 * The browser or the extension restarted while this run was open: every tab
 * id, page document and in-flight navigation it refers to is gone.
 */
function restoreAfterRestart(run) {
  if (!OPEN_PHASES.includes(run.phase)) return false;
  let reverted = 0;
  run.rows.forEach((row) => {
    if (row.status === 'typed' && run.phase !== 'filled') {
      row.status = 'pending';
      row.doc = null;
      row.pendingEvent = null;
      reverted += 1;
    }
  });
  if (reverted) run.rewalkNeeded = true;
  run.tabId = null;
  run.docId = null;
  run.trustedDoc = null;
  run.navigation = null;
  if (run.phase !== 'filled') {
    run.phase = 'paused';
    run.pause = {
      kind: 'restart',
      reason: `The browser or the extension restarted. Open sheet ${run.portalCode} and press Resume.`,
      at: Date.now(),
      notifyBackend: true,
    };
  }
  logLine(run, 'The browser or the extension restarted; the run was restored.', 'warn');
  return true;
}

export async function loadRun() {
  if (state !== undefined) return state;
  if (!loading) {
    loading = (async () => {
      const [stored, marker] = await Promise.all([
        chrome.storage.local.get([KEY]),
        chrome.storage.session.get([SESSION_MARKER]),
      ]);
      const run = stored[KEY] || null;
      const sameSession = marker[SESSION_MARKER] && run && marker[SESSION_MARKER].runId === run.runId;
      if (run && !sameSession && restoreAfterRestart(run)) await persist(run);
      if (run) await markSession(run.runId);
      if (state === undefined) state = run;
      return state;
    })().finally(() => {
      loading = null;
    });
  }
  return loading;
}

/** Apply `mutate(state)` and persist. Resolves to the updated state (null if there is no run). */
export function updateRun(mutate) {
  return withLock(async () => {
    const current = await loadRun();
    if (!current) return null;
    mutate(current);
    current.updatedAt = Date.now();
    await persist(current);
    return current;
  });
}

/**
 * Compare-and-set: apply `mutate` only if the stored run is run `runId` and
 * its phase is one of `fromPhases`. Resolves to the updated run, or null when
 * the run moved on (paused, cancelled, finished or replaced) meanwhile.
 */
export function transition(runId, fromPhases, mutate) {
  return withLock(async () => {
    const current = await loadRun();
    if (!current || current.runId !== runId || !fromPhases.includes(current.phase)) return null;
    mutate(current);
    current.updatedAt = Date.now();
    await persist(current);
    return current;
  });
}

export function replaceRun(next) {
  return withLock(async () => {
    await loadRun(); // settle a pending first load so it cannot overwrite `next`
    state = next;
    await persist(next);
    if (next) await markSession(next.runId);
    return next;
  });
}

/** Append a line to the run log shown in the popup and side panel. */
export function logLine(run, text, tone) {
  const entry = { at: Date.now(), text, tone: tone || '' };
  run.log.push(entry);
  if (run.log.length > LOG_LIMIT) run.log.splice(0, run.log.length - LOG_LIMIT);
  return entry;
}

export function createRun({ payload, tab, portalCode, profile, apiBase }) {
  return {
    runId: payload.run_id,
    batchId: payload.batch_id,
    portalCode,
    courseCode: payload.course_code,
    examType: payload.exam_type,
    apiBase: apiBase || '',
    tabId: tab.id,
    profile: { id: profile.id, name: profile.name, version: profile.version },
    phase: 'filling',
    pause: null,
    rows: payload.rows.map((row) => ({
      id: row.batch_row_id,
      enrollment: row.enrollment_no,
      name: row.student_name,
      value: row.value,
      status: 'pending',
      doc: null,
      reported: false,
      pendingEvent: null,
      attempts: 0,
      ms: null,
    })),
    docId: null,
    trustedDoc: null,
    page: null,
    pagesVisited: 0,
    navigation: null,
    navFailures: 0,
    rewalkNeeded: false,
    rewalks: 0,
    transientErrors: 0,
    healsSeen: [],
    counters: { retries: 0, heals: 0, relogins: 0 },
    startedAt: Date.now(),
    filledAt: null,
    finishedAt: null,
    finalStatus: null,
    closedRemotely: false,
    log: [],
  };
}

function percentile(sorted, p) {
  if (!sorted.length) return null;
  return sorted[Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1)];
}

/** What the popup and side panel render. */
export function snapshot(run) {
  if (!run) return null;
  const counts = { pending: 0, typed: 0, saved: 0, failed: 0 };
  run.rows.forEach((row) => {
    counts[row.status] += 1;
  });
  const times = run.rows.map((r) => r.ms).filter((ms) => typeof ms === 'number').sort((a, b) => a - b);
  return {
    runId: run.runId,
    batchId: run.batchId,
    portalCode: run.portalCode,
    courseCode: run.courseCode,
    examType: run.examType,
    tabId: run.tabId,
    profile: run.profile,
    phase: run.phase,
    pause: run.pause,
    total: run.rows.length,
    done: run.rows.length - counts.pending,
    counts,
    page: run.page,
    pagesVisited: run.pagesVisited,
    counters: run.counters,
    startedAt: run.startedAt,
    filledAt: run.filledAt,
    finishedAt: run.finishedAt,
    finalStatus: run.finalStatus,
    closedRemotely: Boolean(run.closedRemotely),
    avgRowMs: times.length ? Math.round(times.reduce((a, b) => a + b, 0) / times.length) : null,
    p95RowMs: percentile(times, 95),
    log: run.log.slice(-200),
  };
}
