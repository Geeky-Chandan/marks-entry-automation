/**
 * Everything the service worker shows the person outside the panels: the
 * toolbar badge, system notifications, and broadcasts to whichever extension
 * pages (popup, side panel) are open.
 */

const BADGE_COLORS = {
  filling: '#1b4d3e',
  navigating: '#1b4d3e',
  paused: '#b45309',
  filled: '#18794e',
  error: '#b42318',
};

/** Send to every open extension page. Nobody listening is normal (popup closed). */
export function broadcast(message) {
  chrome.runtime.sendMessage(message).catch(() => {});
}

/** Badge text: progress percent while filling, "||" paused, "OK" filled, cleared otherwise. */
export async function updateBadge(run) {
  let text = '';
  if (run && (run.phase === 'filling' || run.phase === 'navigating')) {
    text = `${run.total ? Math.floor((run.done / run.total) * 100) : 0}%`;
  } else if (run && run.phase === 'paused') {
    text = '||';
  } else if (run && run.phase === 'filled') {
    text = run.counts.failed ? '!' : 'OK';
  }
  const color = run && run.phase === 'filled' && run.counts.failed ? BADGE_COLORS.error : BADGE_COLORS[run && run.phase];
  await chrome.action.setBadgeText({ text });
  if (color) await chrome.action.setBadgeBackgroundColor({ color });
}

/** A system notification; the same id replaces the previous one instead of stacking. */
export function notify(id, title, message) {
  chrome.notifications
    .create(id, {
      type: 'basic',
      iconUrl: chrome.runtime.getURL('assets/icon128.png'),
      title,
      message,
      priority: 1,
    })
    .catch(() => {});
}
