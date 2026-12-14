/**
 * The extension's run engine: fills an approved batch into the portal tab,
 * page by page, and survives everything a real browser session throws at it.
 *
 *            start                     all rows typed or saved
 *   (none) ───────▶ filling ─────────────────────────────────▶ filled ──▶ finished
 *                    │   ▲  Save & Next                           (person reviews,
 *                    ▼   │  (page loaded)                          submits, records
 *                 navigating                                       the reference)
 *                    │
 *       session expired / tab left the sheet / Pause / portal error /
 *       sheet cannot be verified / browser restarted
 *                    ▼
 *                  paused ── signed in again on the sheet (auto) or Resume ──▶ filling
 *
 *   any open phase ── run closed in the web app (409 / finished status) ──▶ finished
 *
 * Design rules
 * - Event driven and restartable. The loop never waits for a page load: it
 *   clicks Save & Next, records `navigation` in durable state and returns;
 *   chrome.tabs.onUpdated (status "complete") calls drive() again. A killed
 *   service worker picks up from storage on the next event; a navigation that
 *   never completes (network error page, a load that hangs) times out and is
 *   retried from page 1.
 * - Phase changes are compare-and-set (run-store transition): the loop moves
 *   filling -> navigating -> filling -> filled only while the run is still in
 *   the phase it expects, so Pause and Cancel always win, and nothing is
 *   clicked or opened for a run that was paused, cancelled or replaced.
 * - Convergent. Each pass looks at what the page actually holds. A field that
 *   already shows the right mark is not retyped; rows whose page was lost
 *   before saving go back to pending and the sheet is re-walked from page 1.
 *   Rows count as saved only on positive evidence that Save & Next reached
 *   the next page in the same tab (page N+1 by the indicator); anything else
 *   re-checks them, which is always safe.
 * - Exactly one terminal event per student (row.fill / row.already_done /
 *   row.fail), queued when the row settles: saved by Save & Next, found
 *   already saved, given up, or typed on the last page when the sheet is
 *   filled. Its client_event_id is fixed when the outcome is decided, so a
 *   crash between "decided" and "queued" re-queues the same id and the
 *   backend de-duplicates it.
 * - The sheet is verified, never assumed: by the URL through paths.entry, or
 *   by the profile's optional `sheet_code` element. A page that cannot be
 *   verified is filled only if the run reached it by its own navigation from
 *   a verified page in the same tab, or the person confirmed it.
 * - Never submits. The only click is next_page (Save & Next saves drafts), and
 *   never on the last page. preview_submit, final_submit and anything that
 *   reads or acts like them are refused by the content script.
 */
import '../shared/profile.js';
import { api, currentApiBase } from './api.js';
import { broadcast, notify, updateBadge } from './notify.js';
import {
  FINISHED_RUN_STATUSES,
  enqueueControl,
  enqueueEvent,
  flush,
  pendingCount,
  setRunClosedHandler,
} from './outbox.js';
import {
  TabUnavailableError,
  getTab,
  isPortalUrl,
  portalAccess,
  resolvePortalTab,
  tabCall,
} from './portal-tabs.js';
import { getProfile } from './profile-store.js';
import {
  ACTIVE_PHASES,
  ALL_PHASES,
  OPEN_PHASES,
  createRun,
  loadRun,
  logLine,
  replaceRun,
  snapshot,
  transition,
} from './run-store.js';
import { getSettings } from './settings.js';

const { portalCodeFromUrl, entryUrl, entryCarriesCode, checkSheet, isEntryPageUrl, originOf } =
  globalThis.MarksProfile;

const MAX_ROW_ATTEMPTS = 3;
const MAX_TRANSIENT_ERRORS = 5;
const MAX_REWALKS = 3;
const MAX_NAV_FAILURES = 3;
const INSPECT_WAIT_MS = 4000;
const RETURN_TRIES = 2; // redirects to the sheet per session pause
const PAUSE_REASON_MAX = 480; // the backend accepts at most 500 characters
const PAUSE_DETAIL_MAX = 4000;
const REMOTE_CHECK_TIMEOUT_MS = 4000;
const REMOTE_CHECK_EVERY_MS = 10000;
const IDLE_REMOTE_CHECK_MS = 60000;
const DEFAULT_TIMINGS = Object.freeze({
  navigationTimeoutMs: 30000, // a navigation that has not produced a readable page by then failed
  returnCooldownMs: 15000, // between two redirects to the sheet after a re-login
});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** An error the UI can act on (`code`), e.g. ask the person to confirm the sheet. */
export class ControlError extends Error {
  constructor(message, code, details) {
    super(message);
    this.name = 'ControlError';
    this.code = code;
    this.details = details || null;
  }
}

/** Timings, overridable in chrome.storage.local `debugTimings` (tests only). */
async function timings() {
  const { debugTimings } = await chrome.storage.local.get(['debugTimings']);
  return Object.assign({}, DEFAULT_TIMINGS, debugTimings || {});
}

/** Same comparison as the content script: case/space-insensitive, or equal numbers. */
function sameValue(actual, expected) {
  const a = String(actual == null ? '' : actual).trim();
  const b = String(expected == null ? '' : expected).trim();
  if (a.toUpperCase() === b.toUpperCase()) return true;
  return a !== '' && b !== '' && Number.isFinite(Number(a)) && Number(a) === Number(b);
}

function clip(text, max) {
  const value = String(text == null ? '' : text);
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

/* ------------------------------------------------------- state plumbing */

function publish(run, entry) {
  const view = snapshot(run);
  delete view.log;
  broadcast({ type: 'RUN_UPDATE', run: view, entry: entry || null });
  updateBadge(view).catch(() => {});
}

/**
 * Mutate run `runId` if it is still in one of the phases `from`, optionally
 * log a line, and tell the UI. Resolves to null when the run moved on.
 */
async function move(runId, from, mutate, line, tone) {
  let entry = null;
  const run = await transition(runId, from, (r) => {
    mutate(r);
    if (line) entry = logLine(r, line, tone);
  });
  if (run) publish(run, entry);
  return run;
}

/** Is run `runId` still the current run, in one of `phases`? */
async function live(runId, phases = ['filling']) {
  const run = await loadRun();
  return Boolean(run) && run.runId === runId && phases.includes(run.phase);
}

function rowIn(run, row) {
  return run.rows.find((r) => r.id === row.id) || row;
}

/** Rows typed into a page that is gone go back to pending; the sheet must be re-walked. */
function revertTyped(run, keepDoc) {
  let reverted = 0;
  run.rows.forEach((row) => {
    if (row.status === 'typed' && row.doc !== keepDoc) {
      row.status = 'pending';
      row.doc = null;
      row.pendingEvent = null;
      reverted += 1;
    }
  });
  if (reverted) run.rewalkNeeded = true;
  return reverted;
}

function fillEvent(row) {
  return { action: 'row.fill', status: 'SUCCESS', message: `${row.enrollment} (${row.name}) set to ${row.value}.` };
}

/** The row's terminal event with its idempotency key, fixed now (see the header). */
function terminalEvent(row, event) {
  return row.reported ? null : { ...event, batch_row_id: row.id, client_event_id: crypto.randomUUID() };
}

/** Decide a row's outcome now and queue its single terminal event. */
async function settleRow(runId, row, status, event, line, tone) {
  const run = await move(
    runId,
    ALL_PHASES,
    (r) => {
      const target = rowIn(r, row);
      target.status = status;
      target.pendingEvent = null;
      target.event = terminalEvent(target, event);
    },
    line,
    tone,
  );
  if (run) await deliverRowEvents(run);
}

/** Queue every decided-but-unqueued row event. */
async function deliverRowEvents(run) {
  for (const row of run.rows) {
    if (row.event && !row.reported) {
      await enqueueEvent(run.runId, row.event);
      await transition(run.runId, ALL_PHASES, (r) => {
        const target = rowIn(r, row);
        target.reported = true;
        target.event = null;
      });
    }
  }
}

/** Report fallback locators, once per element and candidate per page load. */
async function reportHeals(runId, heals, docId) {
  for (const heal of heals || []) {
    const id = `${docId}|${heal.element}|${heal.index}`;
    const run = await loadRun();
    if (!run || run.runId !== runId || run.healsSeen.includes(id)) continue;
    await move(
      runId,
      ALL_PHASES,
      (r) => {
        r.healsSeen.push(id);
        r.counters.heals += 1;
      },
      `Healed ${heal.element}: fallback #${heal.index + 1} (${heal.candidate}) matched.`,
      'warn',
    );
    await enqueueEvent(runId, {
      action: 'locator.healed',
      status: 'WARNING',
      message: `${heal.element} located with fallback candidate #${heal.index + 1}: ${heal.candidate}`,
      meta: { element: heal.element, candidate: heal.candidate, index: heal.index },
    });
  }
}

let recheckTimer = null;

/** Look again at `when` (a navigation deadline); the watchdog alarm backs this up. */
function recheckAt(when) {
  clearTimeout(recheckTimer);
  recheckTimer = setTimeout(() => {
    recheckTimer = null;
    drive();
  }, Math.max(0, when - Date.now()) + 250);
}

/* ------------------------------------------------- the run on the backend */

/** The run's status on the backend, or null when it cannot be read right now. */
async function remoteStatus(runId) {
  try {
    const run = await api(`/api/runs/${runId}`, { timeoutMs: REMOTE_CHECK_TIMEOUT_MS });
    return (run && run.status) || null;
  } catch (error) {
    return null; // offline or not allowed: the run goes on, the outbox catches up later
  }
}

/**
 * The run was closed elsewhere (cancelled in the web app): stop at once.
 * Registered with the outbox, which reports 409s and finished statuses.
 */
async function runClosedElsewhere(runId, { status } = {}) {
  const current = await loadRun();
  if (!current || current.runId !== runId || !OPEN_PHASES.includes(current.phase)) return;
  let final = status;
  if (!final) {
    const remote = await remoteStatus(runId);
    final = remote && FINISHED_RUN_STATUSES.includes(remote) ? remote : 'CANCELLED';
  }
  const run = await move(
    runId,
    OPEN_PHASES,
    (r) => {
      r.phase = 'finished';
      r.finalStatus = final;
      r.finishedAt = Date.now();
      r.pause = null;
      r.navigation = null;
      r.closedRemotely = true;
    },
    `Run #${runId} was closed in the web app (${final.toLowerCase()}). Filling stopped; nothing more is typed or saved.`,
    'bad',
  );
  if (!run) return;
  notify(
    'run-status',
    `Run #${runId} closed in the web app`,
    `The run is ${final.toLowerCase()} on the server. The extension stopped filling sheet ${run.portalCode}.`,
  );
  tabCall(run.tabId, 'SHOW_STATUS', {
    text: `Run #${runId} was closed in the web app. Filling stopped.`,
    tone: 'warn',
    hideAfterMs: 8000,
  }).catch(() => {});
}
setRunClosedHandler(runClosedElsewhere);

let lastRemoteCheck = 0;

/** True (and the run is stopped) when the backend says the run is already closed. */
async function closedRemotely(runId) {
  lastRemoteCheck = Date.now();
  const status = await remoteStatus(runId);
  if (status && FINISHED_RUN_STATUSES.includes(status)) {
    await runClosedElsewhere(runId, { status });
    return true;
  }
  return false;
}

/** closedRemotely(), at most every REMOTE_CHECK_EVERY_MS while typing a long page. */
async function remoteCheckDue(runId) {
  if (Date.now() - lastRemoteCheck < REMOTE_CHECK_EVERY_MS) return false;
  return closedRemotely(runId);
}

/* ------------------------------------------------------------ inspect */

/**
 * Look at the portal tab without starting anything (popup "Current tab" panel
 * and the pre-flight of startRun).
 */
export async function inspectPortalTab(explicitTabId) {
  const tab = await resolvePortalTab(explicitTabId);
  if (!tab) {
    return { ready: false, reason: 'No examination portal tab is open. Open the mark sheet first.' };
  }
  const profile = await getProfile();
  let page;
  try {
    page = await tabCall(tab.id, 'INSPECT_PAGE', { waitMs: 1500 });
  } catch (error) {
    const access = await portalAccess();
    if (!access.granted) {
      return {
        ready: false,
        needsPermission: true,
        origin: access.origin,
        tabId: tab.id,
        url: tab.url,
        reason: `Allow the extension to work on ${access.origin} (button below), then try again.`,
      };
    }
    return {
      ready: false,
      tabId: tab.id,
      url: tab.url,
      reason: 'This tab is not an examination portal page. Open the marks entry sheet in the portal, then try again.',
    };
  }
  return { ...page, portalCode: portalCodeFromUrl(profile, tab.url), tabId: tab.id, url: tab.url };
}

/* -------------------------------------------------------------- start */

const UNVERIFIED_START =
  'This tab does not show which sheet it is (neither its address nor the portal profile names the ' +
  'sheet), so the extension cannot check that it is the right one. Make sure it is the sheet of the ' +
  'selected batch, then confirm.';

export async function startRun({ batchId, tabId, confirmSheet = false }) {
  const existing = await loadRun();
  if (existing && OPEN_PHASES.includes(existing.phase)) {
    throw new Error(
      `Run #${existing.runId} is still open (${existing.phase}). Record it as complete or cancel it first.`,
    );
  }
  const info = await inspectPortalTab(tabId);
  if (!info.ready) throw new Error(info.reason || 'The portal page is not ready.');
  if (!info.portalCode && !info.sheetText && !confirmSheet) {
    throw new ControlError(UNVERIFIED_START, 'SHEET_UNVERIFIED');
  }
  const tab = await getTab(info.tabId);
  const profile = await getProfile();

  let payload;
  try {
    payload = await api(`/api/extension/batches/${batchId}/run`, {
      method: 'POST',
      body: { portal_url: tab.url || '' },
    });
  } catch (error) {
    const body = error.payload || {};
    const detail = body.detail && typeof body.detail === 'object' ? body.detail : {};
    const match = /Run #(\d+)/.exec(error.message || '');
    const openRunId = Number(body.run_id || detail.run_id || (match && match[1])) || null;
    if (error.status === 409 && openRunId) {
      throw new ControlError(
        `${error.message} It is not open in this browser (it may be left over from a browser ` +
          'restart). Close it here, then start again.',
        'RUN_OPEN_ELSEWHERE',
        { runId: openRunId },
      );
    }
    throw error;
  }

  const sheet = checkSheet(profile, tab.url, info.sheetText, payload.portal_code);
  const refuse = async (message, status) => {
    await api(`/api/extension/runs/${payload.run_id}/finish`, {
      method: 'POST',
      body: { status, error_message: message },
    }).catch(() => {});
  };
  if (sheet.verdict === 'mismatch') {
    await refuse(`Open tab is sheet ${sheet.seen}, batch expects ${payload.portal_code}.`, 'FAILED');
    throw new Error(
      `This tab shows sheet ${sheet.seen}, but the batch is for ${payload.portal_code}. Open the correct sheet first.`,
    );
  }
  if (sheet.verdict === 'unknown' && !confirmSheet) {
    await refuse('The sheet in the tab could not be verified.', 'CANCELLED');
    throw new ControlError(UNVERIFIED_START, 'SHEET_UNVERIFIED');
  }

  const run = createRun({
    payload,
    tab,
    portalCode: payload.portal_code || info.portalCode,
    profile,
    apiBase: await currentApiBase(),
  });
  run.trustedDoc = info.docId; // verified, or confirmed by the person
  const entry = logLine(
    run,
    `Run #${run.runId} started on ${run.portalCode}: ${run.rows.length} record(s), profile "${profile.name}"` +
      (sheet.verdict === 'match' ? '.' : ' (sheet confirmed by you).'),
  );
  await replaceRun(run);
  publish(run, entry);
  drive();
  return { runId: run.runId, total: run.rows.length, portalCode: run.portalCode };
}

/* --------------------------------------------------------------- loop */

let driving = null;
let again = false;

/**
 * Advance the current run as far as the page allows. Safe to call any time
 * from any event; concurrent calls coalesce into one more pass.
 */
export function drive() {
  if (driving) {
    again = true;
    return driving;
  }
  driving = (async () => {
    try {
      do {
        again = false;
        await step();
      } while (again);
    } catch (error) {
      console.error('Run loop failed', error);
      const run = await loadRun();
      if (run && ['filling', 'navigating'].includes(run.phase)) {
        await pause('error', `Unexpected problem: ${error.message}. Press Resume to try again.`, run.runId);
      }
    } finally {
      driving = null;
    }
  })();
  return driving;
}

async function step() {
  let run = await loadRun();
  if (!run || !ACTIVE_PHASES.includes(run.phase)) return;
  const runId = run.runId;
  await deliverRowEvents(run);
  const limits = await timings();

  const tab = await getTab(run.tabId);
  if (!tab) {
    if (run.phase !== 'paused') {
      await pause('tab', 'The portal tab was closed. Open the mark sheet again and press Resume.', runId);
    }
    return;
  }
  const nav = run.phase === 'navigating' ? run.navigation : null;
  const deadline = nav ? nav.at + limits.navigationTimeoutMs : 0;
  if (tab.status !== 'complete') {
    // onUpdated calls back when the load finishes - unless it never does.
    if (nav && Date.now() > deadline) return navigationFailed(runId, tab, 'did not finish loading');
    if (nav) recheckAt(deadline);
    return;
  }

  let page;
  try {
    page = await tabCall(tab.id, 'INSPECT_PAGE', { waitMs: INSPECT_WAIT_MS, portalCode: run.portalCode });
  } catch (error) {
    if (!(error instanceof TabUnavailableError)) throw error;
    if (run.phase === 'paused') return;
    if (!(await isPortalUrl(tab.url))) {
      return pause(
        'portal',
        `The portal tab moved to ${originOf(tab.url) || 'another page'}. Open the mark sheet again and press Resume.`,
        runId,
      );
    }
    // A portal address the content script cannot run in: the browser's own
    // error page (connection lost, server not answering) or a page between loads.
    if (nav) {
      if (Date.now() > deadline) return navigationFailed(runId, tab, 'could not be reached');
      recheckAt(deadline);
      return;
    }
    const since = run.blindSince || Date.now();
    if (Date.now() - since > limits.navigationTimeoutMs) {
      return pause('portal', 'The portal page cannot be read (the connection may have dropped). Open the mark sheet again and press Resume.', runId);
    }
    if (!run.blindSince) {
      await move(runId, ['filling'], (r) => {
        r.blindSince = since;
      });
    }
    recheckAt(since + limits.navigationTimeoutMs);
    return;
  }
  if (page.error) throw new Error(page.message);

  const profile = await getProfile();
  run = await loadRun();
  if (!run || run.runId !== runId) return;
  if (run.blindSince) {
    await move(runId, ACTIVE_PHASES, (r) => {
      r.blindSince = null;
    });
  }
  if (run.phase === 'paused') {
    await whilePaused(run, tab, page, profile);
    return;
  }
  if (run.navigation) {
    if (!(await arrive(runId, run, tab, page, limits))) return;
  } else if (run.docId && page.docId !== run.docId) {
    // The page changed under us (reload, the person navigated): typed values are gone.
    const moved = await move(
      runId,
      ['filling'],
      (r) => revertTyped(r, page.docId),
      'The portal page was reloaded; re-checking the sheet.',
      'warn',
    );
    if (!moved) return;
  }

  if (page.kind === 'login') return pause('session', 'Portal session expired - sign in again.', runId);
  if (page.kind === 'error') return recoverFromPortalError(runId, tab, page, profile);
  if (page.kind === 'entry') return fillPage(runId, tab, page, profile);
  return pause(
    'portal',
    `The tab left the mark sheet (now on a ${page.kind} page). Open sheet ${run.portalCode} again and press Resume.`,
    runId,
  );
}

/**
 * Did Save & Next store the page? Only positive evidence counts: the next page
 * arrived in the same tab by a normal navigation, and it is page N+1 by the
 * indicator (or, without page numbers, it no longer shows the rows typed).
 */
async function saveEvidence(run, nav, tab, page) {
  if (nav.purpose !== 'next' || page.kind !== 'entry' || page.validationError) return { saved: false };
  const lost = (why) => ({ saved: false, note: `${why} Rows typed on the previous page are re-checked.` });
  if (nav.tabId !== undefined && nav.tabId !== tab.id) return lost('The sheet is now open in another tab.');
  if (page.navigationType === 'reload' || page.navigationType === 'back_forward') {
    return lost('This page was reloaded or reached with Back/Forward, not by Save & Next.');
  }
  if (nav.fromPage && page.page) {
    if (page.page.page === nav.fromPage.page + 1) return { saved: true };
    return lost(`Expected page ${nav.fromPage.page + 1} after Save & Next, but the tab shows page ${page.page.page}.`);
  }
  const typed = run.rows.filter((row) => row.status === 'typed' && row.doc === nav.fromDoc);
  if (!typed.length) return { saved: true };
  try {
    const scan = await tabCall(tab.id, 'SCAN_ROWS', {
      rows: typed.map((row) => ({ enrollment: row.enrollment })),
      portalCode: run.portalCode,
    });
    if (scan.rows.some((row) => row.found)) return lost('The portal showed the same rows again after Save & Next.');
    return { saved: true };
  } catch (error) {
    return lost('The new page could not be checked.');
  }
}

/** A navigation we started has landed (or not yet). Returns true when the loop may continue. */
async function arrive(runId, run, tab, page, limits) {
  const nav = run.navigation;
  if (page.docId === nav.fromDoc) {
    if (Date.now() - nav.at > limits.navigationTimeoutMs) {
      await move(runId, ['navigating', 'filling'], (r) => {
        r.navigation = null;
      });
      await pause('portal', 'The portal did not open the next page. Check the tab, then press Resume.', runId);
    } else {
      recheckAt(nav.at + limits.navigationTimeoutMs);
    }
    return false;
  }
  const { saved, note } = await saveEvidence(run, nav, tab, page);
  const moved = await move(
    runId,
    ['navigating', 'filling'],
    (r) => {
      r.rows.forEach((row) => {
        if (saved && row.status === 'typed' && row.doc === nav.fromDoc) {
          row.status = 'saved';
          row.event = terminalEvent(row, row.pendingEvent || fillEvent(row));
          row.pendingEvent = null;
        }
      });
      revertTyped(r, page.docId);
      // Reached by our own navigation, in the same tab, from a page known to be the sheet.
      if (nav.trusted && nav.tabId === tab.id) r.trustedDoc = page.docId;
      r.navigation = null;
      r.navFailures = 0;
      r.phase = 'filling';
    },
    note || null,
    'warn',
  );
  if (!moved) return false;
  await deliverRowEvents(moved);
  if (nav.purpose === 'next' && page.kind === 'entry' && page.validationError) {
    await pause('portal', `The portal rejected the page: ${page.validationError}`, runId);
    return false;
  }
  return true;
}

/**
 * Leave the current page for `url` (a URL of this run's sheet); anything typed
 * but unsaved there is re-done later. Nothing happens if the run was paused
 * or cancelled meanwhile.
 */
async function navigate(runId, tab, url, purpose, fromDoc, line, trusted = true) {
  const run = await move(
    runId,
    ['filling', 'navigating'],
    (r) => {
      revertTyped(r, null);
      r.navigation = { fromDoc, fromPage: null, tabId: tab.id, at: Date.now(), purpose, trusted };
      r.phase = 'navigating';
      if (purpose === 'rewalk' || purpose === 'restart' || purpose === 'retry') {
        r.pagesVisited = 0;
        r.rewalkNeeded = false;
      }
      if (purpose === 'rewalk') r.rewalks += 1;
    },
    line,
  );
  if (!run) return false;
  await chrome.tabs.update(tab.id, { url });
  return true;
}

/**
 * A navigation produced no readable page in time: the browser shows its
 * error page (the save POST never reached the portal, or its answer was
 * lost), or the load hangs. Whether the page was saved is unknown, so the
 * typed rows go back to pending and the sheet is opened again from page 1,
 * with backoff; after MAX_NAV_FAILURES the run pauses and says so.
 */
async function navigationFailed(runId, tab, why) {
  const run = await loadRun();
  if (!run || run.runId !== runId || run.phase !== 'navigating') return;
  const profile = await getProfile();
  const failures = (run.navFailures || 0) + 1;
  const limits = await timings();
  const seconds = Math.round(limits.navigationTimeoutMs / 1000);
  await enqueueEvent(runId, {
    action: 'portal.transient_error',
    status: 'WARNING',
    message: `The portal page ${why} within ${seconds} s.`,
    attempt: failures,
  });
  if (failures > MAX_NAV_FAILURES || !entryCarriesCode(profile)) {
    await move(runId, ['navigating'], (r) => {
      revertTyped(r, null);
      r.navigation = null;
      r.navFailures = 0;
    });
    return pause(
      'portal',
      `The portal could not be reached (the page ${why} ${failures} time(s)). Check the connection, open sheet ${run.portalCode} and press Resume.`,
      runId,
    );
  }
  const delay = Math.min(8000, 1000 * 2 ** (failures - 1));
  const moved = await move(
    runId,
    ['navigating'],
    (r) => {
      r.navFailures = failures;
    },
    `The portal page ${why}; opening the sheet again from page 1 in ${Math.round(delay / 1000)} s (${failures}/${MAX_NAV_FAILURES}).`,
    'warn',
  );
  if (!moved) return;
  await sleep(delay);
  if (!(await live(runId, ['navigating']))) return;
  // Never assume the save happened: re-walking is convergent (saved values show up as already done).
  await navigate(runId, tab, entryUrl(profile, run.portalCode, originOf(tab.url) || profile.origin), 'retry', null, null);
}

async function fillPage(runId, tab, page, profile) {
  let run = await loadRun();
  if (!run || run.runId !== runId) return;
  const sheet = checkSheet(profile, tab.url, page.sheetText, run.portalCode);
  if (sheet.verdict === 'mismatch') {
    return pause(
      'sheet',
      `This tab now shows sheet ${sheet.seen}; the run is for ${run.portalCode}. Open the right sheet and press Resume.`,
      runId,
    );
  }
  if (sheet.verdict === 'unknown' && run.trustedDoc !== page.docId) {
    return pause(
      'sheet',
      `The extension cannot tell which sheet this tab shows. Check that it is sheet ${run.portalCode}, then press Resume and confirm.`,
      runId,
    );
  }

  const fresh = page.docId !== run.docId;
  if (fresh || (sheet.verdict === 'match' && run.trustedDoc !== page.docId)) {
    const where = page.page ? `Page ${page.page.page} of ${page.page.of}` : `Page ${run.pagesVisited + 1}`;
    run = await move(
      runId,
      ['filling'],
      (r) => {
        if (sheet.verdict === 'match') r.trustedDoc = page.docId;
        if (!fresh) return;
        r.docId = page.docId;
        r.pagesVisited += 1;
        r.page = page.page;
        r.transientErrors = 0;
        r.healsSeen = [];
      },
      fresh ? `${where}: ${page.rowCount} row(s) on screen.` : null,
    );
    if (!run) return;
    if (fresh) {
      await enqueueEvent(runId, {
        action: 'portal.page',
        status: 'INFO',
        message: `${where} of sheet ${run.portalCode}.`,
        meta: { page: page.page ? page.page.page : run.pagesVisited, of: page.page ? page.page.of : null },
      });
      if (await closedRemotely(runId)) return;
    }
  }
  await reportHeals(runId, page.heals, page.docId);

  const firstPage = page.page ? page.page.page === 1 : true;
  const canOpenSheet = entryCarriesCode(profile);
  const entryHere = entryUrl(profile, run.portalCode, originOf(tab.url));
  if (run.rewalkNeeded) {
    if (!firstPage) {
      if (run.rewalks >= MAX_REWALKS) {
        return pause('portal', 'Some pages were lost several times before they could be saved. Check the portal, then press Resume.', runId);
      }
      if (!canOpenSheet) {
        return pause('portal', `Some rows were not saved. Open page 1 of sheet ${run.portalCode}, then press Resume.`, runId);
      }
      return navigate(runId, tab, entryHere, 'rewalk', page.docId, 'Going back to page 1 to re-check rows that were not saved.');
    }
    run = await move(runId, ['filling'], (r) => {
      r.rewalkNeeded = false;
    });
    if (!run) return;
  } else if (fresh && run.pagesVisited === 1 && !firstPage) {
    if (!canOpenSheet) {
      return pause('portal', `Open page 1 of sheet ${run.portalCode}, then press Resume.`, runId);
    }
    return navigate(runId, tab, entryHere, 'restart', page.docId, 'Starting from page 1 of the sheet.');
  }
  const maxPages = Number(profile.flow.max_pages) || 50;
  if (run.pagesVisited > maxPages) {
    return pause('portal', `The sheet has more than ${maxPages} pages (profile flow.max_pages). Check the portal profile.`, runId);
  }

  const targets = run.rows.filter(
    (row) => row.status === 'pending' || (row.status === 'typed' && row.doc === page.docId),
  );
  if (targets.length) {
    let scan;
    try {
      scan = await tabCall(tab.id, 'SCAN_ROWS', {
        rows: targets.map((row) => ({ enrollment: row.enrollment })),
        portalCode: run.portalCode,
      });
    } catch (error) {
      if (error instanceof TabUnavailableError) return; // the page is changing; onUpdated drives again
      throw error;
    }
    await reportHeals(runId, scan.heals, page.docId);
    const onPage = new Map(scan.rows.filter((r) => r.found).map((r) => [r.enrollment, r]));
    const settings = await getSettings();
    const total = run.rows.length;

    for (const row of targets) {
      if (!(await live(runId))) return; // paused, cancelled or closed meanwhile
      if (await remoteCheckDue(runId)) return; // closed in the web app meanwhile
      const seen = onPage.get(row.enrollment);
      if (!seen) continue;
      if (sameValue(seen.value, row.value)) {
        if (row.status === 'typed') continue; // our own typing, still in place
        if (seen.typedHere) {
          // Typed into this very page earlier (e.g. before a restart) but not saved yet.
          await move(runId, ALL_PHASES, (r) => {
            const target = rowIn(r, row);
            target.status = 'typed';
            target.doc = page.docId;
            target.pendingEvent = target.pendingEvent || fillEvent(target);
          });
          continue;
        }
        await settleRow(
          runId,
          row,
          'saved',
          { action: 'row.already_done', status: 'SUCCESS', message: `${row.enrollment} already shows ${row.value} on the portal.` },
          `${row.enrollment} already shows ${row.value}.`,
          'ok',
        );
        continue;
      }
      const index = run.rows.indexOf(row) + 1;
      if ((await fillRow(runId, tab, row, page, settings, index, total)) === null) return;
    }
  }

  if (!(await live(runId))) return;
  run = await loadRun();
  if (!run.rows.some((row) => row.status === 'pending')) return completeFill(runId, tab);
  const lastByIndicator = Boolean(page.page) && page.page.page >= page.page.of;
  if (page.hasNext && !lastByIndicator) return clickNext(runId, tab, page);
  if (page.page && !lastByIndicator) {
    return pause(
      'portal',
      `Page ${page.page.page} of ${page.page.of} has no Save & Next control the extension may press` +
        `${page.nextRefused ? ` (${page.nextRefused})` : ''}. Check the portal profile, then press Resume.`,
      runId,
    );
  }

  // Last page: whatever is still pending is not on this sheet.
  for (const row of run.rows.filter((r) => r.status === 'pending')) {
    if (!(await live(runId))) return;
    const message =
      run.pagesVisited > 1
        ? `${row.enrollment}: not found on any page of sheet ${run.portalCode}.`
        : `${row.enrollment}: No input on the portal for enrollment ${row.enrollment}.`;
    await settleRow(runId, row, 'failed', { action: 'row.fail', status: 'FAILED', message }, message, 'bad');
  }
  return completeFill(runId, tab);
}

/**
 * Type one mark, verify it, retry with backoff. Returns null when the run
 * stopped (paused, cancelled) or the tab stopped answering.
 */
async function fillRow(runId, tab, row, page, settings, index, total) {
  const run = await loadRun();
  for (let attempt = 1; attempt <= MAX_ROW_ATTEMPTS; attempt += 1) {
    if (!(await live(runId))) return null;
    let result;
    try {
      result = await tabCall(tab.id, 'FILL_ROW', {
        enrollment: row.enrollment,
        value: row.value,
        portalCode: run.portalCode,
        typingDelayMs: settings.typingDelayMs,
        index,
        total,
      });
    } catch (error) {
      if (error instanceof TabUnavailableError) return null;
      throw error;
    }
    await reportHeals(runId, result.heals, page.docId);

    if (result.ok) {
      const pageNo = page.page ? page.page.page : run.pagesVisited;
      // Typed, not saved: the outcome is reported when the page is saved (or the sheet is filled).
      await move(
        runId,
        ALL_PHASES,
        (r) => {
          const target = rowIn(r, row);
          target.status = 'typed';
          target.doc = page.docId;
          target.attempts = attempt;
          target.ms = result.durationMs;
          target.pendingEvent = {
            ...fillEvent(target),
            duration_ms: result.durationMs,
            attempt,
            meta: {
              page: pageNo,
              healed: (result.heals || []).map(({ element, candidate, index: i }) => ({ element, candidate, index: i })),
            },
          };
        },
        `${row.enrollment} → ${row.value}`,
        'ok',
      );
      return true;
    }

    if (attempt < MAX_ROW_ATTEMPTS) {
      await move(
        runId,
        ALL_PHASES,
        (r) => {
          r.counters.retries += 1;
        },
        `${row.enrollment}: ${result.message} Retrying (${attempt + 1}/${MAX_ROW_ATTEMPTS}).`,
        'warn',
      );
      await enqueueEvent(runId, {
        action: 'row.retry',
        status: 'WARNING',
        message: `${row.enrollment}: ${result.message}`,
        attempt,
        meta: { attempt, error: result.message, enrollment: row.enrollment },
      });
      await sleep(250 * attempt);
      continue;
    }
    await move(runId, ALL_PHASES, (r) => {
      rowIn(r, row).attempts = attempt;
    });
    const message = `${row.enrollment}: ${result.message}`;
    await settleRow(runId, row, 'failed', { action: 'row.fail', status: 'FAILED', message, attempt }, message, 'bad');
    return false;
  }
  return false;
}

async function clickNext(runId, tab, page) {
  if (await closedRemotely(runId)) return;
  // Compare-and-set: only a run that is still filling moves on. A Pause or
  // Cancel that landed while the last row was typed wins, and nothing is pressed.
  const run = await move(
    runId,
    ['filling'],
    (r) => {
      r.phase = 'navigating';
      r.navigation = {
        fromDoc: page.docId,
        fromPage: page.page || null,
        tabId: tab.id,
        at: Date.now(),
        purpose: 'next',
        trusted: r.trustedDoc === page.docId,
      };
    },
    'Save & Next: saving this page as a draft and opening the next one.',
  );
  if (!run) return;
  let reply;
  try {
    reply = await tabCall(tab.id, 'CLICK_NEXT', { portalCode: run.portalCode });
  } catch (error) {
    if (error instanceof TabUnavailableError) return; // already navigating (or the deadline catches it)
    throw error;
  }
  if (!reply.ok) {
    await move(runId, ['navigating'], (r) => {
      r.navigation = null;
    });
    return pause('portal', reply.message, runId);
  }
  await reportHeals(runId, reply.heals, page.docId);
}

async function completeFill(runId, tab) {
  const before = snapshot(await loadRun());
  const filled = before.counts.typed + before.counts.saved;
  const summary =
    `Filled ${filled} of ${before.total}` +
    (before.counts.failed ? `, ${before.counts.failed} failed` : '') +
    '. Review the sheet, click Save & Preview, then Final Submit yourself.';
  const run = await move(
    runId,
    ['filling'],
    (r) => {
      r.phase = 'filled';
      r.filledAt = Date.now();
      // Rows typed on the last page are final now: the person previews and submits them.
      r.rows.forEach((row) => {
        if (row.status === 'typed' && !row.event) {
          row.event = terminalEvent(row, row.pendingEvent || fillEvent(row));
          row.pendingEvent = null;
        }
      });
    },
    summary,
    before.counts.failed ? 'bad' : 'ok',
  );
  if (!run) return; // paused or cancelled meanwhile
  await deliverRowEvents(run);
  try {
    await tabCall(tab.id, 'HIGHLIGHT_SUBMIT');
  } catch (error) {
    /* the person may already have moved on */
  }
  notify('run-status', `Sheet ${before.portalCode} filled`, summary);
  flush();
}

async function recoverFromPortalError(runId, tab, page, profile) {
  const run = await loadRun();
  const count = run.transientErrors + 1;
  await enqueueEvent(runId, {
    action: 'portal.transient_error',
    status: 'WARNING',
    message: 'The portal returned a temporary error page.',
    attempt: count,
  });
  if (count > MAX_TRANSIENT_ERRORS) {
    return pause('portal', 'The portal keeps returning error pages. Try again later and press Resume.', runId);
  }
  const delay = Math.min(8000, 1000 * 2 ** (count - 1));
  const moved = await move(
    runId,
    ['filling', 'navigating'],
    (r) => {
      r.transientErrors = count;
    },
    `Portal error page (attempt ${count}); retrying in ${Math.round(delay / 1000)} s.`,
    'warn',
  );
  if (!moved) return;
  await sleep(delay);
  if (!(await live(runId, ['filling', 'navigating']))) return;
  // Re-GET the sheet page if that is what failed; a failed POST cannot be
  // reloaded safely, so walk the sheet again from page 1 instead.
  if (isEntryPageUrl(profile, tab.url, run.portalCode)) {
    return navigate(runId, tab, tab.url, 'reload', page.docId, null, false);
  }
  if (!entryCarriesCode(profile)) {
    return pause('portal', `The portal returned an error page. Open sheet ${run.portalCode} again and press Resume.`, runId);
  }
  return navigate(runId, tab, entryUrl(profile, run.portalCode, originOf(tab.url)), 'rewalk', page.docId, null);
}

/* ------------------------------------------------------ pause / resume */

/** Tell the backend; a reason longer than it accepts goes in full as an event first. */
async function sendPause(runId, reason) {
  const short = clip(reason, PAUSE_REASON_MAX);
  if (short !== reason) {
    await enqueueEvent(runId, {
      action: 'run.pause_detail',
      status: 'WARNING',
      message: clip(reason, PAUSE_DETAIL_MAX),
    });
  }
  await enqueueControl(runId, 'pause', { reason: short });
}

/**
 * Stop filling and tell the backend why. `kind` is session | user | portal |
 * tab | sheet | error | restart; only `session` resumes by itself (see
 * whilePaused). Only a run that is filling or navigating can be paused: a
 * paused, filled, cancelled or finished run is left alone.
 */
export async function pause(kind, reason, runId) {
  const settings = await getSettings();
  const current = await loadRun();
  if (!current) return;
  const run = await move(
    runId === undefined ? current.runId : runId,
    ['filling', 'navigating'],
    (r) => {
      // The page of an expired session or a closed tab is gone: anything typed
      // there was not saved, and a navigation in flight there cannot be
      // verified. Other kinds keep typed rows: if the page is still there on
      // resume they stand; if not, step() notices the new document and reverts them.
      if (kind === 'session' || kind === 'tab') {
        revertTyped(r, null);
        r.navigation = null;
      }
      if (kind === 'session') r.counters.relogins += 1;
      r.phase = 'paused';
      r.pause = { kind, reason, at: Date.now() };
    },
    `Paused: ${reason}`,
    'warn',
  );
  if (!run) return;
  await sendPause(run.runId, reason);
  const view = snapshot(run);
  if (kind === 'session') {
    notify(
      'run-status',
      'Portal session expired',
      settings.autoResume
        ? 'Portal session expired - sign in again; filling resumes automatically.'
        : 'Portal session expired - sign in again, then press Resume in the extension.',
    );
  } else if (kind !== 'user') {
    notify('run-status', `Run #${run.runId} paused`, reason);
  }
  tabCall(run.tabId, 'SHOW_STATUS', { text: `Paused: ${reason}`, done: view.done, total: view.total, tone: 'warn' }).catch(() => {});
}

/** Pause requested by the person. */
export async function pauseRun() {
  const run = await loadRun();
  if (!run || !['filling', 'navigating'].includes(run.phase)) throw new Error('Nothing is being filled right now.');
  await pause('user', 'Paused from the extension.', run.runId);
  return snapshot(await loadRun());
}

/**
 * Continue a paused run in the portal tab. A sheet that cannot be verified
 * needs `confirmSheet` (the person checked it); a different sheet is refused.
 */
export async function resumeRun({ auto = false, confirmSheet = false } = {}) {
  const run = await loadRun();
  if (!run || run.phase !== 'paused') throw new Error('There is no paused run to resume.');
  if (await closedRemotely(run.runId)) {
    throw new Error(`Run #${run.runId} was closed in the web app; nothing more is filled.`);
  }
  let tab = await getTab(run.tabId);
  if (!tab || !(await isPortalUrl(tab.url))) tab = await resolvePortalTab(null);
  if (!tab || !(await isPortalUrl(tab.url))) {
    throw new Error(`Open sheet ${run.portalCode} in the portal, then press Resume.`);
  }
  const profile = await getProfile();
  let page = null;
  try {
    page = await tabCall(tab.id, 'INSPECT_PAGE', { waitMs: 1500, portalCode: run.portalCode });
  } catch (error) {
    page = null; // the loop looks again once the page is readable
  }
  let confirmedDoc = null;
  if (page && page.kind === 'entry') {
    const sheet = checkSheet(profile, tab.url, page.sheetText, run.portalCode);
    if (sheet.verdict === 'mismatch') {
      throw new Error(
        `This tab shows sheet ${sheet.seen}, but run #${run.runId} is for ${run.portalCode}. Open the right sheet, then press Resume.`,
      );
    }
    if (sheet.verdict === 'unknown' && page.docId !== run.trustedDoc) {
      if (!confirmSheet) {
        throw new ControlError(
          `The extension cannot tell which sheet this tab shows. Check that it is sheet ${run.portalCode}, then confirm.`,
          'SHEET_UNVERIFIED',
          { portalCode: run.portalCode },
        );
      }
      confirmedDoc = page.docId;
    }
  }
  const relogin = Boolean(run.pause && run.pause.kind === 'session' && page && page.signedIn);
  const resumed = await move(
    run.runId,
    ['paused'],
    (r) => {
      r.phase = 'filling';
      r.pause = null;
      r.tabId = tab.id;
      r.transientErrors = 0;
      r.rewalks = 0;
      r.navFailures = 0;
      r.blindSince = null;
      if (confirmedDoc) r.trustedDoc = confirmedDoc;
    },
    auto ? 'Signed in again - resuming automatically.' : confirmedDoc ? 'Resumed (sheet confirmed by you).' : 'Resumed.',
    'ok',
  );
  if (!resumed) throw new Error('The run is no longer paused.');
  if (relogin) {
    await enqueueEvent(run.runId, { action: 'portal.relogin', status: 'INFO', message: 'Signed in to the portal again.' });
  }
  await enqueueControl(run.runId, 'resume', {});
  if (auto) notify('run-status', 'Filling resumed', `Signed in again - filling sheet ${run.portalCode} continues.`);
  drive();
  return snapshot(await loadRun());
}

/** Stop redirecting and ask the person to open the sheet (once per pause). */
async function askToOpenSheet(run, why) {
  if (run.pause && run.pause.gaveUp) return;
  const text = `${why} Open sheet ${run.portalCode} yourself, then press Resume.`;
  const moved = await move(
    run.runId,
    ['paused'],
    (r) => {
      if (r.pause) r.pause.gaveUp = true;
    },
    text,
    'warn',
  );
  if (moved) notify('run-status', 'Open the mark sheet', text);
}

/**
 * While paused for an expired session: once the person has signed in again,
 * bring the tab back to the sheet (at most RETURN_TRIES times per pause, at
 * least returnCooldownMs apart) and resume when it shows this run's sheet
 * (when auto-resume is on). An interstitial the portal shows after sign-in
 * (password change, notices) is left to the person after that.
 */
async function whilePaused(run, tab, page, profile) {
  if (!run.pause || run.pause.kind !== 'session') return;
  if (!(await getSettings()).autoResume) return;
  if (page.kind === 'login' || !page.signedIn) return;
  if (page.kind === 'entry') {
    const sheet = checkSheet(profile, tab.url, page.sheetText, run.portalCode);
    if (sheet.verdict === 'match') {
      await resumeRun({ auto: true }).catch((error) => console.warn('Auto-resume failed', error));
      return;
    }
    await askToOpenSheet(
      run,
      sheet.verdict === 'mismatch'
        ? `Signed in again, but this tab shows sheet ${sheet.seen}.`
        : 'Signed in again, but the extension cannot tell which sheet this tab shows.',
    );
    return;
  }
  if (!entryCarriesCode(profile)) {
    await askToOpenSheet(run, 'Signed in again.');
    return;
  }
  const tries = run.pause.returnTries || 0;
  if (tries >= RETURN_TRIES) {
    await askToOpenSheet(run, `Signed in again, but the portal did not open sheet ${run.portalCode}.`);
    return;
  }
  const { returnCooldownMs } = await timings();
  if (run.pause.returnedAt && Date.now() - run.pause.returnedAt < returnCooldownMs) return;
  const moved = await move(
    run.runId,
    ['paused'],
    (r) => {
      r.pause.returnTries = tries + 1;
      r.pause.returnedAt = Date.now();
    },
    `Signed in again - returning to sheet ${run.portalCode}.`,
  );
  if (moved) await chrome.tabs.update(tab.id, { url: entryUrl(profile, run.portalCode, originOf(tab.url)) });
}

/* ------------------------------------------------------- finish / cancel */

/**
 * Close the run on the backend once every event of it has been delivered. A
 * run that was already closed elsewhere (web app) is never re-opened or
 * overwritten: cancelling it again just confirms it, anything else is refused.
 */
export async function finishRun({ runId, status, portalReference, errorMessage }) {
  const id = Number(runId);
  if (!Number.isInteger(id) || id <= 0) throw new Error('Which run? The run id is missing.');
  const wanted = String(status || 'COMPLETED').toUpperCase();
  await flush();

  const local = await loadRun();
  const mine = local && local.runId === id ? local : null;
  let closedAs = mine && mine.closedRemotely ? mine.finalStatus : null;
  if (!closedAs) {
    const remote = await remoteStatus(id);
    if (remote && FINISHED_RUN_STATUSES.includes(remote)) {
      closedAs = remote;
      await runClosedElsewhere(id, { status: remote });
    }
  }
  if (closedAs) {
    if (wanted === 'CANCELLED') return { run: { id, status: closedAs } };
    throw new Error(`Run #${id} was already closed in the web app (${closedAs}). Nothing was recorded.`);
  }

  const left = await pendingCount(id);
  if (left) {
    throw new Error(
      `${left} update(s) of run #${id} have not reached the backend yet. Check the connection, then try again.`,
    );
  }
  const result = await api(`/api/extension/runs/${id}/finish`, {
    method: 'POST',
    body: { status: wanted, portal_reference: portalReference || '', error_message: errorMessage || '' },
  });
  if (mine) {
    await move(
      id,
      OPEN_PHASES,
      (r) => {
        r.phase = 'finished';
        r.finalStatus = result.status;
        r.finishedAt = Date.now();
        r.pause = null;
      },
      `Run #${id} recorded as ${String(result.status).toLowerCase()}.`,
      'ok',
    );
  }
  return { run: result };
}

/** Stop the loop at once, then close the run as CANCELLED. */
export async function cancelRun() {
  const run = await loadRun();
  if (!run || !OPEN_PHASES.includes(run.phase)) throw new Error('There is no open run to cancel.');
  if (run.phase !== 'filled') {
    await move(
      run.runId,
      ['filling', 'navigating', 'paused'],
      (r) => {
        r.phase = 'paused';
        r.pause = { kind: 'user', reason: 'Cancelling...', at: Date.now() };
      },
      'Cancelling...',
      'warn',
    );
  }
  const result = await finishRun({ runId: run.runId, status: 'CANCELLED' });
  tabCall(run.tabId, 'SHOW_STATUS', { text: 'Run cancelled. Nothing was submitted.', tone: 'warn', hideAfterMs: 5000 }).catch(() => {});
  return result;
}

/** Read the acknowledgement reference after the person submitted. */
export async function readReference(tabId) {
  const run = await loadRun();
  const runTab = run ? await getTab(run.tabId) : null;
  const tab = await resolvePortalTab(tabId || (runTab && runTab.id) || null);
  if (!tab) return { reference: '' };
  try {
    return await tabCall(tab.id, 'READ_REFERENCE');
  } catch (error) {
    return { reference: '' };
  }
}

export async function runState() {
  return snapshot(await loadRun());
}

/* ------------------------------------------------------- browser events */

/** chrome.tabs.onUpdated with status "complete". */
export async function onTabComplete(tabId, tab) {
  const run = await loadRun();
  if (!run || !ACTIVE_PHASES.includes(run.phase)) return;
  if (run.tabId === tabId) {
    drive();
    return;
  }
  // Paused for an expired session: follow another portal tab only once the
  // person signed in there (a sign-in page was seen in it first), or when it
  // shows this run's sheet.
  if (!(run.phase === 'paused' && run.pause && run.pause.kind === 'session')) return;
  if (!(await isPortalUrl(tab.url))) return;
  let page;
  try {
    page = await tabCall(tabId, 'INSPECT_PAGE', { waitMs: 1500, portalCode: run.portalCode });
  } catch (error) {
    return;
  }
  const latest = await loadRun();
  if (!latest || latest.runId !== run.runId || latest.phase !== 'paused' || !latest.pause) return;
  if (page.kind === 'login') {
    await move(run.runId, ['paused'], (r) => {
      if (r.pause) r.pause.loginTabs = Array.from(new Set([...(r.pause.loginTabs || []), tabId]));
    });
    return;
  }
  const profile = await getProfile();
  const signedInHere = page.signedIn && (latest.pause.loginTabs || []).includes(tabId);
  const sheetHere = page.kind === 'entry' && checkSheet(profile, tab.url, page.sheetText, run.portalCode).verdict === 'match';
  if (!signedInHere && !sheetHere) return;
  const moved = await move(
    run.runId,
    ['paused'],
    (r) => {
      r.tabId = tabId;
      if (r.pause) {
        r.pause.loginTabs = [];
        r.pause.returnTries = 0;
        r.pause.returnedAt = null;
        r.pause.gaveUp = false;
      }
    },
    'Following the tab where you signed in again.',
  );
  if (moved) drive();
}

export async function onTabRemoved(tabId) {
  const run = await loadRun();
  if (run && run.tabId === tabId && ['filling', 'navigating'].includes(run.phase)) {
    await pause('tab', 'The portal tab was closed. Open the mark sheet again and press Resume.', run.runId);
  }
}

let lastIdleCheck = 0;

/**
 * Alarm tick and service-worker start: continue a run that was interrupted
 * mid-way, report a run restored after a browser restart, and notice a run
 * that was closed in the web app while it waited for the person.
 */
export async function wakeUp() {
  const run = await loadRun(); // restores a run after a browser or extension restart
  if (!run) return;
  if (run.phase === 'paused' && run.pause && run.pause.notifyBackend) {
    const moved = await move(run.runId, ['paused'], (r) => {
      r.pause.notifyBackend = false;
    });
    if (moved) {
      await sendPause(run.runId, run.pause.reason);
      notify('run-status', `Run #${run.runId} paused`, run.pause.reason);
    }
  }
  if (['paused', 'filled'].includes(run.phase) && Date.now() - lastIdleCheck > IDLE_REMOTE_CHECK_MS) {
    lastIdleCheck = Date.now();
    closedRemotely(run.runId).catch(() => {});
  }
  if (['filling', 'navigating'].includes(run.phase)) drive();
  updateBadge(snapshot(await loadRun())).catch(() => {});
}
