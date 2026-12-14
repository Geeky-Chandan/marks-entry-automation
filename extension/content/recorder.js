/**
 * Teach mode overlay, injected on demand into the portal tab from the side panel.
 *
 * It walks the person through a few clicks (marks box, Save & Next, Save &
 * Preview, signed-in user). While it is active every click on the page is
 * intercepted in the capture phase and cancelled, so recording never saves,
 * navigates or submits anything. Each captured element is turned into ranked
 * locator candidates by shared/recorder-core.js and sent to the service worker
 * as RECORDER_CAPTURE; the side panel assembles the profile.
 *
 * Requests: RECORDER_BEGIN {steps, profile, startAt}, RECORDER_END.
 */
(function () {
  'use strict';

  if (window.__marksRecorderLoaded) return;
  window.__marksRecorderLoaded = true;

  const core = globalThis.MarksRecorderCore;
  const CLICKABLE = 'button, a, input[type="submit"], input[type="button"], [role="button"], [role="link"]';

  let session = null; // { steps, index, profile, portalCode, entryPath }
  let panel = null;
  let hovered = null;

  /* ------------------------------------------------------------- overlay */

  function renderPanel(message) {
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'mev-recorder';
      panel.innerHTML =
        '<div class="mev-title">Teach mode</div>' +
        '<div class="mev-step"></div><div class="mev-hint"></div>' +
        '<div class="mev-msg" role="status"></div>' +
        '<div class="mev-actions"><button type="button" data-act="skip">Skip</button>' +
        '<button type="button" data-act="stop">Stop</button></div>';
      panel.addEventListener('click', onPanelClick, true);
      document.body.appendChild(panel);
    }
    const step = session.steps[session.index];
    panel.querySelector('.mev-step').textContent =
      `Step ${session.index + 1} of ${session.steps.length}: ${step.title}`;
    panel.querySelector('.mev-hint').textContent = step.hint || '';
    panel.querySelector('.mev-msg').textContent = message || '';
    panel.querySelector('[data-act="skip"]').hidden = !step.optional;
  }

  function onPanelClick(event) {
    const action = event.target && event.target.getAttribute('data-act');
    if (!action) return;
    event.preventDefault();
    event.stopPropagation();
    if (action === 'skip') {
      send({ type: 'RECORDER_SKIP', key: session.steps[session.index].key });
      advance();
    } else {
      send({ type: 'RECORDER_STOPPED' });
      teardown();
    }
  }

  function setHover(element) {
    if (hovered === element) return;
    if (hovered) hovered.classList.remove('mev-rec-hover');
    hovered = element;
    if (hovered) hovered.classList.add('mev-rec-hover');
  }

  /* ------------------------------------------------------------ capture */

  function send(message) {
    chrome.runtime.sendMessage(message).catch(() => {
      /* the service worker restarts on demand; a lost hint is not fatal */
    });
  }

  function inPanel(node) {
    return Boolean(panel && node && panel.contains(node));
  }

  function targetFor(key, node) {
    if (key === 'marks_input') {
      return node.closest('input, select, textarea');
    }
    if (key === 'next_page' || key === 'preview_submit') return node.closest(CLICKABLE) || node;
    return node;
  }

  function onPointer(event) {
    if (!session || inPanel(event.target)) return;
    // Swallow the whole click so the portal never reacts while recording.
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.type !== 'click') return;

    const step = session.steps[session.index];
    const element = targetFor(step.key, event.target);
    if (!element) {
      renderPanel('That is not an input box. Click the box where a mark is typed.');
      return;
    }
    const capture = core.captureStep(step.key, element, {
      portalCode: session.portalCode,
      doc: document,
      secondLoad: session.secondLoad,
    });
    const primary = capture.elements[step.key] || [];
    if (!primary.length) {
      renderPanel('No reliable locator found for that element. Try clicking it again or a nearby label.');
      return;
    }
    send({
      type: 'RECORDER_CAPTURE',
      capture,
      origin: window.location.origin,
      entryPath: session.entryPath,
      url: window.location.href,
    });
    element.classList.add('mev-rec-done');
    advance();
  }

  function onMove(event) {
    if (!session || inPanel(event.target)) {
      setHover(null);
      return;
    }
    setHover(targetFor(session.steps[session.index].key, event.target));
  }

  function onSubmit(event) {
    if (!session) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function advance() {
    session.index += 1;
    if (session.index >= session.steps.length) {
      send({ type: 'RECORDER_FINISHED' });
      teardown();
      return;
    }
    renderPanel('');
  }

  /* ---------------------------------------------------------- lifecycle */

  const LISTENERS = [
    ['click', onPointer],
    ['mousedown', onPointer],
    ['mouseup', onPointer],
    ['pointerdown', onPointer],
    ['mousemove', onMove],
    ['submit', onSubmit],
  ];

  /**
   * Load this page a second time (same URL, same cookies) and collect its ids
   * and names. Anything that differs between the two loads is generated per
   * load and must not be recorded. Null when the page cannot be re-fetched
   * safely (e.g. it is the result of a POST); the name heuristics still apply.
   */
  async function secondLoad() {
    try {
      const response = await fetch(window.location.href, { credentials: 'include' });
      if (!response.ok) return null;
      const copy = new DOMParser().parseFromString(await response.text(), 'text/html');
      return core.pageTokens(copy);
    } catch (error) {
      return null;
    }
  }

  async function begin({ steps, profile, startAt }) {
    teardown();
    const portalCode = core.guessPortalCode(window.location.href, profile);
    session = {
      steps,
      index: Math.min(Math.max(Number(startAt) || 0, 0), steps.length - 1),
      profile,
      portalCode,
      entryPath: core.pathTemplate(window.location.href, portalCode),
      secondLoad: null,
    };
    LISTENERS.forEach(([type, fn]) => window.addEventListener(type, fn, true));
    renderPanel('Checking which ids are stable…');
    const tokens = await secondLoad();
    if (session) {
      session.secondLoad = tokens;
      renderPanel('');
    }
    return { ok: true, portalCode, url: window.location.href, stabilityChecked: Boolean(tokens) };
  }

  function teardown() {
    LISTENERS.forEach(([type, fn]) => window.removeEventListener(type, fn, true));
    setHover(null);
    document.querySelectorAll('.mev-rec-done').forEach((el) => el.classList.remove('mev-rec-done'));
    if (panel && panel.parentNode) panel.parentNode.removeChild(panel);
    panel = null;
    session = null;
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message) return false;
    if (message.type === 'RECORDER_BEGIN') {
      begin(message).then(sendResponse);
      return true;
    }
    if (message.type === 'RECORDER_END') {
      teardown();
      sendResponse({ ok: true });
      return false;
    }
    return false;
  });
})();
