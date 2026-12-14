/**
 * Options page: backend address, typing delay, auto-resume, and the host
 * permission for the portal's origin (requested here because Chrome only
 * shows the prompt in response to a click on an extension page).
 */
import { requestOrigin, send } from '../shared/ui.js';

const $ = (id) => document.getElementById(id);

function showError(message) {
  $('error').textContent = message || '';
  $('error').hidden = !message;
}

async function renderAccess() {
  try {
    const access = await send('PORTAL_ACCESS');
    const profile = await send('PROFILE');
    if (!$('origin').value) $('origin').value = access.origin || profile.summary.origin;
    $('access-info').textContent = access.granted
      ? `The extension may work on the portal (${access.origin || profile.summary.origin}). Active profile: ${profile.summary.name}.`
      : `Access to ${access.origin} has not been granted yet. Active profile: ${profile.summary.name}.`;
  } catch (error) {
    $('access-info').textContent = error.message;
  }
}

async function load() {
  const settings = await send('GET_SETTINGS');
  $('api-base').value = settings.apiBase;
  $('typing-delay').value = settings.typingDelayMs;
  $('auto-resume').checked = settings.autoResume;
  const commands = await chrome.commands.getAll();
  const fill = commands.find((c) => c.name === 'fill-current-page');
  $('shortcut').textContent = fill
    ? `${fill.shortcut || 'Not set'} - ${fill.description}. Change it at chrome://extensions/shortcuts.`
    : 'No shortcut registered.';
  await renderAccess();
}

$('settings').addEventListener('submit', async (event) => {
  event.preventDefault();
  showError('');
  try {
    await send('SAVE_SETTINGS', {
      apiBase: $('api-base').value,
      typingDelayMs: $('typing-delay').value,
      autoResume: $('auto-resume').checked,
    });
    $('saved').textContent = `Saved at ${new Date().toLocaleTimeString()}.`;
  } catch (error) {
    showError(error.message);
  }
});

$('grant').addEventListener('click', async () => {
  showError('');
  let origin;
  try {
    origin = new URL($('origin').value.trim()).origin;
  } catch (error) {
    showError('Enter the portal address, for example https://exam.university.edu');
    return;
  }
  const granted = await requestOrigin(origin);
  if (!granted) showError(`Access to ${origin} was not granted.`);
  await renderAccess();
});

load().catch((error) => showError(error.message));
