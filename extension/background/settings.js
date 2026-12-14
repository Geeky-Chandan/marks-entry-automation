/**
 * User settings (options page) and the signed-in session.
 *
 * Content scripts run inside portal pages, and Chrome tells extensions to
 * assume such a page can be compromised. By default they may read
 * chrome.storage.local, so restrictStorage() limits it to trusted contexts
 * (extension pages and the service worker) on every worker start; Chrome
 * keeps that setting across restarts. Where a Chrome build cannot restrict
 * local storage, the token goes to chrome.storage.session instead, which is
 * trusted-only by default.
 *
 * The token belongs to the backend that issued it: it is stored with that
 * backend's address and never sent anywhere else. Changing the backend
 * address signs the extension out.
 */

export const DEFAULT_SETTINGS = Object.freeze({
  apiBase: 'http://localhost:8000',
  typingDelayMs: 0, // per keystroke; > 0 types like a person
  autoResume: true, // resume by itself after the person signs in to the portal again
});

const MAX_TYPING_DELAY_MS = 1000;
const AUTH_KEYS = ['token', 'user', 'tokenApiBase'];

let restricted = null;

/** Limit chrome.storage.local to trusted contexts. Resolves to whether that worked. */
export function restrictStorage() {
  if (!restricted) {
    restricted = Promise.resolve()
      .then(() => chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' }))
      .then(
        () => true,
        (error) => {
          console.warn('chrome.storage.local cannot be restricted; the token stays in session storage.', error);
          return false;
        },
      );
  }
  return restricted;
}

/** Where the token lives: local (restricted) when possible, else session. */
async function authArea() {
  return (await restrictStorage()) ? chrome.storage.local : chrome.storage.session;
}

export async function getSettings() {
  const stored = await chrome.storage.local.get(Object.keys(DEFAULT_SETTINGS));
  const settings = { ...DEFAULT_SETTINGS };
  Object.keys(DEFAULT_SETTINGS).forEach((key) => {
    if (stored[key] !== undefined && stored[key] !== null && stored[key] !== '') settings[key] = stored[key];
  });
  return settings;
}

/** Normalize and validate a backend address. */
export function cleanApiBase(value) {
  const text = String(value).trim().replace(/\/+$/, '');
  let url;
  try {
    url = new URL(text);
  } catch (error) {
    throw new Error(`"${text}" is not a valid backend address.`);
  }
  if (!/^https?:$/.test(url.protocol)) throw new Error('The backend address must start with http:// or https://.');
  return text;
}

/**
 * Validate and store a partial settings object; returns the full settings.
 * A different backend address signs the extension out (the token is that
 * backend's, not the new one's).
 */
export async function saveSettings(patch) {
  const clean = {};
  if (patch.apiBase !== undefined) clean.apiBase = cleanApiBase(patch.apiBase);
  if (patch.typingDelayMs !== undefined) {
    const delay = Math.round(Number(patch.typingDelayMs));
    if (!Number.isFinite(delay) || delay < 0 || delay > MAX_TYPING_DELAY_MS) {
      throw new Error(`Typing delay must be between 0 and ${MAX_TYPING_DELAY_MS} ms.`);
    }
    clean.typingDelayMs = delay;
  }
  if (patch.autoResume !== undefined) clean.autoResume = Boolean(patch.autoResume);
  if (clean.apiBase !== undefined && clean.apiBase !== (await getSettings()).apiBase) {
    await clearAuth();
  }
  await chrome.storage.local.set(clean);
  return getSettings();
}

/* ------------------------------------------------------------- session */

/** The token for the configured backend (null when signed in to another one). */
export async function getAuth() {
  const [stored, settings] = await Promise.all([(await authArea()).get(AUTH_KEYS), getSettings()]);
  if (!stored.token) return { token: null, user: null };
  if (stored.tokenApiBase && stored.tokenApiBase !== settings.apiBase) return { token: null, user: null };
  return { token: stored.token, user: stored.user || null };
}

export async function setAuth({ token, user }) {
  const { apiBase } = await getSettings();
  await (await authArea()).set({ token, user, tokenApiBase: apiBase });
}

export async function clearAuth() {
  await Promise.all([
    chrome.storage.local.remove(AUTH_KEYS),
    chrome.storage.session.remove(AUTH_KEYS),
  ]);
}
