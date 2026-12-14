/**
 * Teach mode, service-worker side.
 *
 * The side panel starts a recording on the portal tab; content/recorder.js
 * reports each captured element (RECORDER_CAPTURE); this module keeps the
 * recording in chrome.storage.session, rebroadcasts it to the side panel as
 * RECORDER_UPDATE, builds the profile spec from it and uploads it as an
 * inactive "recorder" profile for an admin to review and activate.
 */
import '../shared/profile.js';
import '../shared/locators.js';
import '../shared/recorder-core.js';
import { api } from './api.js';
import { broadcast } from './notify.js';
import { injectRecorder } from './portal-tabs.js';
import { getProfile } from './profile-store.js';

const { STEPS, buildProfile } = globalThis.MarksRecorderCore;
const KEY = 'recording';

let lock = Promise.resolve();

async function load() {
  return (await chrome.storage.session.get([KEY]))[KEY] || null;
}

async function save(recording) {
  await chrome.storage.session.set({ [KEY]: recording });
  broadcast({ type: 'RECORDER_UPDATE', recording });
  return recording;
}

/**
 * Serialized read-modify-write: the overlay sends the last capture and
 * "finished" back to back, and neither may overwrite the other.
 */
function mutate(fn) {
  const run = lock.then(async () => {
    const recording = await load();
    if (!recording || fn(recording) === false) return recording;
    return save(recording);
  });
  lock = run.catch(() => {});
  return run;
}

/** The tab to teach: the one given, else the active tab of the last focused window. */
async function targetTab(tabId) {
  if (tabId) return chrome.tabs.get(tabId);
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return tab || null;
}

export async function startRecording({ tabId } = {}) {
  const tab = await targetTab(tabId);
  if (!tab || !/^https?:/.test(tab.url || '')) {
    throw new Error('Open the portal mark sheet in the active tab, then start Teach mode.');
  }
  try {
    await injectRecorder(tab.id);
  } catch (error) {
    const origin = new URL(tab.url).origin;
    const err = new Error(`Allow the extension to work on ${origin} first (Options page or the Allow button).`);
    err.origin = origin;
    throw err;
  }
  const profile = await getProfile();
  const begin = await chrome.tabs.sendMessage(tab.id, { type: 'RECORDER_BEGIN', steps: STEPS, profile });
  await lock;
  return save({
    status: 'recording',
    tabId: tab.id,
    url: tab.url,
    origin: new URL(tab.url).origin,
    portalCode: (begin && begin.portalCode) || '',
    entryPath: '',
    enrollment: '',
    steps: STEPS.map((s) => ({ key: s.key, title: s.title, optional: s.optional, state: 'waiting' })),
    elements: {},
    startedAt: Date.now(),
  });
}

/** content/recorder.js reports one captured element. */
export function captured({ capture, origin, entryPath }) {
  return mutate((recording) => {
    if (recording.status !== 'recording') return false;
    Object.assign(recording.elements, capture.elements);
    recording.origin = origin || recording.origin;
    recording.entryPath = entryPath || recording.entryPath;
    recording.enrollment = capture.enrollment || recording.enrollment;
    recording.portalCode = capture.portalCode || recording.portalCode;
    recording.steps.forEach((s) => {
      if (s.key === capture.key) s.state = 'captured';
    });
    return true;
  });
}

export function skipped({ key }) {
  return mutate((recording) => {
    recording.steps.forEach((s) => {
      if (s.key === key) s.state = 'skipped';
    });
  });
}

export function ended(status) {
  return mutate((recording) => {
    recording.status = status;
  });
}

/** Side panel "Stop": close the overlay in the page. */
export async function stopRecording() {
  const recording = await load();
  if (recording && recording.tabId) {
    chrome.tabs.sendMessage(recording.tabId, { type: 'RECORDER_END' }).catch(() => {});
  }
  return ended('stopped');
}

export async function recordingState() {
  return load();
}

/** The profile spec the recording produces, on top of the active profile. */
export async function buildRecordedProfile({ name }) {
  const recording = await load();
  if (!recording || !Object.keys(recording.elements).length) {
    throw new Error('Nothing has been recorded yet.');
  }
  const active = await getProfile();
  const spec = buildProfile(recording, active.spec, {
    name: (name || '').trim() || `Recorded ${recording.origin}`,
  });
  return { spec, recording };
}

/** POST /api/extension/profiles: becomes an inactive profile with source "recorder". */
export async function uploadProfile({ name, notes, spec }) {
  if (!spec || typeof spec !== 'object' || !spec.elements) throw new Error('The profile JSON has no "elements".');
  const cleanName = (name || spec.name || '').trim();
  if (!cleanName) throw new Error('Give the profile a name.');
  return api('/api/extension/profiles', {
    method: 'POST',
    body: { name: cleanName, origin: spec.origin || '', spec: { ...spec, name: cleanName }, notes: notes || '' },
  });
}
