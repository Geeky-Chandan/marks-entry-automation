/**
 * The active portal profile, cached in chrome.storage.local.
 *
 * The backend embeds the active profile in `/ping` (refreshed every time the
 * popup or side panel opens) and serves it at `/profile`. When neither has
 * answered yet - first install, backend down - the builtin profile is used, so
 * the extension always has a complete set of locators.
 */
import '../shared/profile.js';
import { api } from './api.js';

const { normalizeProfile, originOf } = globalThis.MarksProfile;
const CACHE_KEY = 'profileCache';

let memo = null;

/** Store the ProfileOut the backend sent. */
export async function rememberProfile(profileOut, portalUrl) {
  const patch = { [CACHE_KEY]: { profile: profileOut || null, fetchedAt: Date.now() } };
  if (portalUrl) patch.portalUrl = portalUrl;
  await chrome.storage.local.set(patch);
  memo = null;
}

/** Fetch `/api/extension/profile`; keeps the cached copy when the backend is unreachable. */
export async function refreshProfile() {
  try {
    await rememberProfile(await api('/api/extension/profile'));
  } catch (error) {
    // Older backend or offline: the cache (or the builtin) stays in use.
  }
  return getProfile();
}

/** The active profile, normalized (required keys always present). */
export async function getProfile() {
  if (memo) return memo;
  const stored = await chrome.storage.local.get([CACHE_KEY]);
  const cached = stored[CACHE_KEY];
  memo = normalizeProfile(cached && cached.profile);
  return memo;
}

/** What the UI shows about the profile in use. */
export async function profileSummary() {
  const profile = await getProfile();
  const stored = await chrome.storage.local.get([CACHE_KEY]);
  return {
    id: profile.id,
    name: profile.name,
    version: profile.version,
    source: profile.source,
    origin: profile.origin,
    fetchedAt: (stored[CACHE_KEY] && stored[CACHE_KEY].fetchedAt) || null,
  };
}

/** Origins the extension treats as "the portal": the profile origin and the configured portal URL. */
export async function portalOrigins() {
  const profile = await getProfile();
  const { portalUrl } = await chrome.storage.local.get(['portalUrl']);
  return Array.from(new Set([profile.origin, originOf(portalUrl || '')].filter(Boolean)));
}
