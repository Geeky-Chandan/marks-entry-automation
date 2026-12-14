/**
 * Popup: the compact launcher. Sign in, pick a batch, fill the open sheet,
 * watch progress, record the reference. Everything is in the shared
 * controller (../shared/ui.js) that the side panel uses too; this file only
 * adds the launcher buttons.
 */
import { createController } from '../shared/ui.js';

let windowId = null;
// chrome.sidePanel.open() must run synchronously inside the click, so learn
// the window id up front.
chrome.windows.getCurrent().then((win) => {
  windowId = win.id;
});

document.getElementById('open-panel').addEventListener('click', () => {
  chrome.sidePanel
    .open({ windowId })
    .then(() => window.close())
    .catch((error) => {
      const box = document.getElementById('error');
      box.textContent = `Could not open the side panel: ${error.message}`;
      box.hidden = false;
    });
});

document.getElementById('open-options').addEventListener('click', () => chrome.runtime.openOptionsPage());

createController().start();
