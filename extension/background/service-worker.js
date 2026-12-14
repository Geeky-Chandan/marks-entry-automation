/**
 * Background service worker: entry point and message router.
 *
 * The only component that holds the auth token and talks to the backend. The
 * popup and side panel render; the content script reads and types; neither
 * sees a credential. Content scripts run inside portal pages, which Chrome
 * tells extensions to treat as possibly compromised, so:
 *   - chrome.storage.local is restricted to trusted contexts (settings.js);
 *   - every request must come from this extension, and all but the Teach
 *     mode reports must come from one of its own pages (popup, side panel,
 *     options); Teach mode reports are accepted only from the tab being
 *     recorded.
 *
 *   popup / side panel / options ──runtime message──▶ service worker ──fetch──▶ FastAPI
 *                ▲                                        │   ▲
 *                └──────── RUN_UPDATE / RECORDER_UPDATE ──┘   │ outbox (offline-safe)
 *                                                         │
 *                                     chrome.tabs.sendMessage
 *                                                         ▼
 *                                  content script ──▶ examination portal
 *
 * All listeners are registered synchronously at top level so Chrome can wake
 * the worker for them; durable state lives in chrome.storage, never in
 * module variables alone.
 */
import { api } from './api.js';
import { notify } from './notify.js';
import { flush, flushNow, stats as outboxStats } from './outbox.js';
import { portalAccess } from './portal-tabs.js';
import { getProfile, profileSummary, refreshProfile, rememberProfile } from './profile-store.js';
import * as recorder from './recorder.js';
import {
  cancelRun,
  finishRun,
  inspectPortalTab,
  onTabComplete,
  onTabRemoved,
  pauseRun,
  readReference,
  resumeRun,
  runState,
  startRun,
  wakeUp,
} from './run-controller.js';
import { cleanApiBase, clearAuth, getAuth, getSettings, restrictStorage, saveSettings, setAuth } from './settings.js';

const FLUSH_ALARM = 'outbox-flush';
const WATCHDOG_ALARM = 'run-watchdog';

// Before anything is stored: keep content scripts out of chrome.storage.local.
restrictStorage();

/* ------------------------------------------------------------ operations */

/**
 * A run belongs to the backend it was started on: its events, controls and
 * finish must go there, so the backend cannot be switched while it is open.
 */
async function guardBackendSwitch(apiBase) {
  if (apiBase === undefined || apiBase === null || apiBase === '') return;
  const next = cleanApiBase(apiBase);
  if (next === (await getSettings()).apiBase) return;
  const run = await runState();
  if (run && ['filling', 'navigating', 'paused', 'filled'].includes(run.phase)) {
    throw new Error(
      `Run #${run.runId} is still open on the current backend. Record it as complete or cancel it ` +
        'before switching to another backend.',
    );
  }
}

async function saveSettingsChecked(patch) {
  await guardBackendSwitch(patch && patch.apiBase);
  return saveSettings(patch || {});
}

async function signIn({ email, password, apiBase }) {
  if (apiBase) await saveSettingsChecked({ apiBase });
  const data = await api('/api/auth/login', { method: 'POST', body: { email, password }, auth: false });
  await setAuth({ token: data.token, user: data.user });
  flushNow().catch(() => {}); // events that waited for a sign-in go now
  status().catch(() => {}); // fetch the profile in the background
  return { user: data.user };
}

/** Handshake: who is signed in, which portal and profile are active, outbox health. */
async function status() {
  const [{ token, user }, settings] = await Promise.all([getAuth(), getSettings()]);
  if (!token) return { signedIn: false, apiBase: settings.apiBase, settings };
  const ping = await api('/api/extension/ping');
  if (ping.profile) await rememberProfile(ping.profile, ping.portal_url);
  else {
    await chrome.storage.local.set({ portalUrl: ping.portal_url });
    await refreshProfile();
  }
  return {
    signedIn: true,
    user: ping.user || user,
    portalUrl: ping.portal_url,
    serverVersion: ping.server_version || null,
    apiBase: settings.apiBase,
    settings,
    profile: await profileSummary(),
    outbox: await outboxStats(),
  };
}

async function listBatches() {
  return { batches: await api('/api/extension/batches') };
}

/**
 * Keyboard shortcut: resume a paused run, or fill the current tab with the
 * batch last chosen in the popup or side panel.
 */
async function onFillCommand(tab) {
  const run = await runState();
  try {
    if (run && run.phase === 'paused') {
      await resumeRun();
      return;
    }
    if (run && ['filling', 'navigating'].includes(run.phase)) {
      notify('command', 'Already filling', `Run #${run.runId} is filling sheet ${run.portalCode}.`);
      return;
    }
    const { lastBatchId } = await chrome.storage.local.get(['lastBatchId']);
    if (!lastBatchId) {
      if (tab) await chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
      notify('command', 'Choose a batch first', 'Pick an approved batch in the side panel, then press the shortcut again.');
      return;
    }
    const started = await startRun({ batchId: lastBatchId, tabId: tab && tab.id });
    notify('command', 'Filling started', `Run #${started.runId}: ${started.total} record(s) on ${started.portalCode}.`);
  } catch (error) {
    if (error.code === 'SHEET_UNVERIFIED' && tab) {
      // Confirming the sheet needs the person: offer it in the side panel.
      await chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
      notify('command', 'Confirm the sheet', `${error.message} Use the side panel to confirm.`);
      return;
    }
    notify('command', 'Could not fill this page', error.message);
  }
}

/* -------------------------------------------------------- message router */

const HANDLERS = {
  // session
  SIGN_IN: signIn,
  SIGN_OUT: async () => {
    await clearAuth();
    return { ok: true };
  },
  STATUS: () => status(),
  DEMO_ACCOUNTS: () => api('/api/auth/demo-accounts', { auth: false }),
  // settings (options page)
  GET_SETTINGS: () => getSettings(),
  SAVE_SETTINGS: (payload) => saveSettingsChecked(payload),
  SET_API_BASE: async ({ apiBase }) => ({ apiBase: (await saveSettingsChecked({ apiBase })).apiBase }),
  PORTAL_ACCESS: () => portalAccess(),
  PROFILE: async () => ({ summary: await profileSummary(), spec: (await getProfile()).spec }),
  REFRESH_PROFILE: async () => {
    await refreshProfile();
    return profileSummary();
  },
  // batches and runs
  LIST_BATCHES: () => listBatches(),
  SELECT_BATCH: async ({ batchId }) => {
    await chrome.storage.local.set({ lastBatchId: batchId || null });
    return { batchId };
  },
  INSPECT_TAB: (payload) => inspectPortalTab(payload && payload.tabId),
  FILL_TAB: (payload) =>
    startRun({ batchId: payload.batchId, tabId: payload.tabId, confirmSheet: payload.confirmSheet === true }),
  RUN_STATE: () => runState().then((run) => ({ run })),
  PAUSE_RUN: () => pauseRun(),
  RESUME_RUN: (payload) => resumeRun({ confirmSheet: Boolean(payload && payload.confirmSheet === true) }),
  CANCEL_RUN: () => cancelRun(),
  FINISH_RUN: (payload) => finishRun(payload),
  READ_REFERENCE: (payload) => readReference(payload && payload.tabId),
  OUTBOX_STATS: () => outboxStats(),
  OUTBOX_FLUSH: () => flushNow(),
  // Teach mode: side panel requests
  RECORDER_START: (payload) => recorder.startRecording(payload),
  RECORDER_STOP: () => recorder.stopRecording(),
  RECORDER_STATE: () => recorder.recordingState().then((recording) => ({ recording })),
  RECORDER_BUILD: (payload) => recorder.buildRecordedProfile(payload),
  UPLOAD_PROFILE: (payload) => recorder.uploadProfile(payload),
};

/** Teach mode reports from content/recorder.js: the only messages a web page context may send. */
const RECORDER_REPORTS = {
  RECORDER_CAPTURE: (payload) => recorder.captured(payload),
  RECORDER_SKIP: (payload) => recorder.skipped(payload),
  RECORDER_FINISHED: () => recorder.ended('done'),
  RECORDER_STOPPED: () => recorder.ended('stopped'),
};

/** A page of this extension (popup, side panel, options), not a content script in a web page. */
function fromExtensionPage(sender) {
  const own = chrome.runtime.getURL('');
  return Boolean(sender) && typeof sender.url === 'string' && sender.url.startsWith(own) &&
    (!sender.origin || own.startsWith(sender.origin));
}

/** Who may send what. Resolves to the handler, or throws why the sender is refused. */
async function authorize(type, sender) {
  if (!sender || sender.id !== chrome.runtime.id) throw new Error('Unknown sender.');
  if (RECORDER_REPORTS[type]) {
    const recording = await recorder.recordingState();
    if (!sender.tab || !recording || recording.status !== 'recording' || recording.tabId !== sender.tab.id) {
      throw new Error('Teach mode is not recording in this tab.');
    }
    return RECORDER_REPORTS[type];
  }
  if (!fromExtensionPage(sender)) throw new Error(`${type} is only accepted from the extension's own pages.`);
  return HANDLERS[type];
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  const type = message && message.type;
  if (!HANDLERS[type] && !RECORDER_REPORTS[type]) return false;
  authorize(type, sender)
    .then((handler) => handler(message.payload || message))
    .then((data) => sendResponse({ success: true, data }))
    .catch((error) =>
      sendResponse({
        success: false,
        error: error.message || String(error),
        code: error.code || null,
        details: error.details || null,
      }),
    );
  return true; // keep the channel open for the async reply
});

/* ------------------------------------------------------- browser events */

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status === 'complete') onTabComplete(tabId, tab);
});

chrome.tabs.onRemoved.addListener((tabId) => {
  onTabRemoved(tabId);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === FLUSH_ALARM) flush();
  if (alarm.name === WATCHDOG_ALARM) wakeUp();
});

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === 'fill-current-page') onFillCommand(tab);
});

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false }).catch(() => {});
});

// Start with the browser, so a run that was open when it closed is restored
// (paused) and reported straight away rather than at the next click.
chrome.runtime.onStartup.addListener(() => {
  wakeUp();
});

/** Create the periodic ticks once; re-creating on every wake-up would keep resetting them. */
async function ensureAlarms() {
  for (const name of [FLUSH_ALARM, WATCHDOG_ALARM]) {
    if (!(await chrome.alarms.get(name))) chrome.alarms.create(name, { periodInMinutes: 0.5 });
  }
}

// Every wake-up: keep the periodic ticks, deliver queued events, continue an interrupted run.
ensureAlarms();
flush();
wakeUp();
