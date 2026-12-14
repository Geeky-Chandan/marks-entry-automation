/**
 * Finding the portal tab and talking to the content script in it.
 *
 * The content script is declared for the bundled portal; on any other portal
 * it is injected on demand, which works once the person granted that origin
 * (options page or the "Allow access" button).
 */
import { getProfile, portalOrigins } from './profile-store.js';

const DEV_PORTAL = /^https?:\/\/(localhost|127\.0\.0\.1):9000\//;
const FILLER_FILES = ['shared/locators.js', 'content/content.js'];
const RECORDER_FILES = ['shared/locators.js', 'shared/profile.js', 'shared/recorder-core.js', 'content/recorder.js'];
const OVERLAY_CSS = ['content/overlay.css'];

export class TabUnavailableError extends Error {}

function originOf(url) {
  try {
    return new URL(url).origin;
  } catch (error) {
    return '';
  }
}

export async function isPortalUrl(url) {
  if (!url) return false;
  if (DEV_PORTAL.test(url)) return true;
  return (await portalOrigins()).includes(originOf(url));
}

/** Origins that still need a host permission grant, with the first one called out for the UI. */
export async function portalAccess() {
  const origins = (await portalOrigins()).filter((o) => !DEV_PORTAL.test(o + '/'));
  for (const origin of origins) {
    if (!(await chrome.permissions.contains({ origins: [origin + '/*'] }))) {
      return { origin, granted: false };
    }
  }
  return { origin: origins[0] || '', granted: true };
}

/**
 * The tab to work on. The active tab is not reliable (the popup can be a tab,
 * the person may be looking at the web app), so prefer a tab on the portal:
 * the active one in this window, any in this window, any anywhere.
 */
export async function resolvePortalTab(explicitTabId) {
  if (explicitTabId) {
    try {
      return await chrome.tabs.get(explicitTabId);
    } catch (error) {
      return null;
    }
  }
  const pick = async (tabs) => {
    const flags = await Promise.all(tabs.map((tab) => isPortalUrl(tab.url)));
    const portal = tabs.filter((_t, i) => flags[i]);
    return portal.find((tab) => tab.active) || portal[0] || null;
  };
  const inWindow = await pick(await chrome.tabs.query({ lastFocusedWindow: true }));
  if (inWindow) return inWindow;
  const anywhere = await pick(await chrome.tabs.query({}));
  if (anywhere) return anywhere;
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return active || null;
}

export async function getTab(tabId) {
  if (!tabId) return null;
  try {
    return await chrome.tabs.get(tabId);
  } catch (error) {
    return null;
  }
}

async function inject(tabId, files) {
  await chrome.scripting.insertCSS({ target: { tabId }, files: OVERLAY_CSS });
  await chrome.scripting.executeScript({ target: { tabId }, files });
}

/** Make sure the filler content script answers in this tab; inject it if needed. */
export async function ensureContentScript(tabId) {
  try {
    const pong = await chrome.tabs.sendMessage(tabId, { type: 'CS_PING' });
    if (pong && pong.ok) return pong;
  } catch (error) {
    /* not injected yet (or the page is between loads) */
  }
  const tab = await getTab(tabId);
  if (!tab || !(await isPortalUrl(tab.url))) {
    throw new TabUnavailableError('This tab is not an examination portal page.');
  }
  try {
    await inject(tabId, FILLER_FILES);
    return await chrome.tabs.sendMessage(tabId, { type: 'CS_PING' });
  } catch (error) {
    throw new TabUnavailableError(error.message || String(error));
  }
}

/**
 * Send one request to the filler in a tab, with the active profile attached.
 * Throws TabUnavailableError when the tab cannot answer (navigating, closed,
 * not a portal page).
 */
export async function tabCall(tabId, type, payload = {}) {
  await ensureContentScript(tabId);
  const profile = await getProfile();
  let reply;
  try {
    reply = await chrome.tabs.sendMessage(tabId, { ...payload, type, profile });
  } catch (error) {
    throw new TabUnavailableError(error.message || String(error));
  }
  if (reply === undefined) throw new TabUnavailableError('The portal page did not answer.');
  return reply;
}

/** Inject Teach mode into a tab (any http(s) page the extension may access). */
export async function injectRecorder(tabId) {
  await inject(tabId, RECORDER_FILES);
}
