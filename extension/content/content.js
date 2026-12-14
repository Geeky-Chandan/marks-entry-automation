/**
 * Content script: the filler that runs inside the examination portal page.
 *
 * It holds no credentials and never calls the backend. The service worker
 * sends it the active portal profile with every request; every element is
 * found through the profile's ordered locator candidates (shared/locators.js),
 * so nothing about a particular portal is hardcoded here. When a fallback
 * candidate had to be used (a "heal") the result says so, and the service
 * worker reports it.
 *
 * Safety: there is no code path that clicks the profile's `preview_submit` or
 * `final_submit` elements. The only click this script performs is `next_page`
 * (Save & Next, which saves a draft), and that click is refused when the
 * element (see forbiddenReason):
 *   - is, contains, or sits inside a preview_submit / final_submit match;
 *   - would send the same request as one of them (same form action, method
 *     and button name/value, or the same link);
 *   - reads differently from the profile's own `text=` candidates for
 *     next_page (a wizard button that says "Save & Next" on page 1 and
 *     "Submit" on the last page);
 *   - reads like a commit (submit, preview, final, confirm, lock, freeze,
 *     declaration) and the profile did not name that exact text for next_page;
 *   - is on the last page by the page indicator ("Page 3 of 3").
 *

 * Requests (all carry `profile`): CS_PING, INSPECT_PAGE, SCAN_ROWS, FILL_ROW,
 * CLICK_NEXT, HIGHLIGHT_SUBMIT, READ_REFERENCE, SHOW_STATUS.
 */
(function () {
  'use strict';

  // Declared for the bundled portal and injected on demand elsewhere: run once per document.
  if (window.__marksEntryAssistantLoaded) return;
  window.__marksEntryAssistantLoaded = true;

  const L = globalThis.MarksLocators;
  // Identifies this page load. getRandomValues (unlike randomUUID) also exists
  // on plain-http portals, which are not secure contexts.
  const DOC_ID = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) =>
    b.toString(16).padStart(2, '0'),
  ).join('');
  const DECISIVE_KEYS = ['entry_table', 'username_input', 'confirm_table', 'success_banner', 'error_page'];

  /* ------------------------------------------------------------ helpers */

  function sleep(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
  }

  /** Resolve one profile element; records heals into `heals` when given. */
  function find(profile, key, vars, heals) {
    const candidates = (profile && profile.elements && profile.elements[key]) || [];
    const result = L.resolve(candidates, { vars, root: document, key });
    if (heals && result.healed) heals.push(L.healRecord(result));
    return result.element ? result : null;
  }

  function textOf(hit) {
    return hit ? hit.element.textContent.replace(/\s+/g, ' ').trim() : '';
  }

  /** Two marks are the same if they match ignoring case/space, or are equal numbers. */
  function sameValue(actual, expected) {
    const a = String(actual == null ? '' : actual).trim();
    const b = String(expected == null ? '' : expected).trim();
    if (a.toUpperCase() === b.toUpperCase()) return true;
    const na = Number(a);
    const nb = Number(b);
    return a !== '' && b !== '' && Number.isFinite(na) && Number.isFinite(nb) && na === nb;
  }

  function currentValue(element) {
    return element.value == null ? '' : String(element.value);
  }

  /** Merge heal records so the same fallback is reported once per request. */
  function uniqueHeals(heals) {
    const seen = new Map();
    heals.filter(Boolean).forEach((h) => {
      const id = `${h.element}|${h.index}`;
      if (seen.has(id)) seen.get(id).count += 1;
      else seen.set(id, Object.assign({ count: 1 }, h));
    });
    return Array.from(seen.values());
  }

  /**
   * Wait until the page shows something decisive (entry table, sign-in form,
   * confirmation, success, error) or the timeout passes. Uses a
   * MutationObserver so pages that render late are handled.
   */
  function waitForDecisive(profile, timeoutMs) {
    const ready = () =>
      DECISIVE_KEYS.some((key) => (key === 'entry_table' ? findEntryTable(profile) : find(profile, key, {})));
    if (ready() || timeoutMs <= 0) return Promise.resolve();
    return new Promise((resolve) => {
      let pending = false;
      const finish = () => {
        observer.disconnect();
        window.clearTimeout(timer);
        resolve();
      };
      const observer = new MutationObserver(() => {
        if (pending) return;
        pending = true;
        window.setTimeout(() => {
          pending = false;
          if (ready()) finish();
        }, 50);
      });
      observer.observe(document.documentElement, { childList: true, subtree: true });
      const timer = window.setTimeout(finish, timeoutMs);
    });
  }

  /* ------------------------------------------------------------- overlay */

  let overlay = null;
  let hideTimer = null;

  function ensureOverlay() {
    if (overlay && document.body.contains(overlay)) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'mev-overlay';
    overlay.setAttribute('role', 'status');
    overlay.innerHTML =
      '<div class="mev-title">Marks Entry Assistant</div>' +
      '<div class="mev-status">Ready</div>' +
      '<div class="mev-bar"><span></span></div>' +
      '<div class="mev-note">Filling only. You submit.</div>';
    document.body.appendChild(overlay);
    return overlay;
  }

  function showStatus({ text, done, total, tone, note, hideAfterMs }) {
    const node = ensureOverlay();
    window.clearTimeout(hideTimer);
    node.dataset.tone = tone || 'info';
    node.querySelector('.mev-status').textContent = text || '';
    const percent = total ? Math.round((done / total) * 100) : 0;
    node.querySelector('.mev-bar span').style.width = `${percent}%`;
    if (note) node.querySelector('.mev-note').textContent = note;
    if (hideAfterMs) {
      hideTimer = window.setTimeout(() => {
        if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
        overlay = null;
      }, hideAfterMs);
    }
  }

  /* ---------------------------------------------------------- page read */

  function pageInfo(profile, heals) {
    const hit = find(profile, 'page_indicator', {}, heals);
    const match = textOf(hit).match(/(\d+)\s*(?:of|\/)\s*(\d+)/i);
    return match ? { page: Number(match[1]), of: Number(match[2]) } : null;
  }

  const EDITABLE = 'input:not([type="hidden"]):not([type="submit"]):not([type="button"]), select, textarea';

  function countRows(table) {
    return Array.from(table.querySelectorAll('tr')).filter((tr) => tr.querySelector(EDITABLE)).length;
  }

  /**
   * The marks table: the first `entry_table` match that holds editable
   * fields. A loose fallback such as `table.grid` also matches read-only
   * tables (the list of sheets), which must not count as an entry page.
   */
  function findEntryTable(profile, heals) {
    const hit = find(profile, 'entry_table', {});
    if (!hit) return null;
    const table = hit.elements.find((el) => el.querySelector(EDITABLE));
    if (!table) return null;
    if (heals && hit.healed) heals.push(L.healRecord(hit));
    return table;
  }

  /**
   * What the tab is showing: `entry`, `login` (sign-in form, or an entry page
   * without the session marker: the session expired), `confirm`, `success`,
   * `error` (transient portal error) or `other`.
   */
  /** How this document was reached: navigate | reload | back_forward | prerender. */
  function navigationType() {
    try {
      const entry = performance.getEntriesByType('navigation')[0];
      return (entry && entry.type) || '';
    } catch (error) {
      return '';
    }
  }

  async function inspectPage({ profile, waitMs, portalCode }) {
    await waitForDecisive(profile, waitMs === undefined ? 4000 : waitMs);
    const heals = [];
    const signedIn = Boolean(find(profile, 'session_marker', {}, heals));
    const table = findEntryTable(profile, heals);
    const loginForm =
      find(profile, 'username_input', {}, heals) && find(profile, 'password_input', {}, heals);
    const validation = find(profile, 'validation_error', {}, heals);

    let kind = 'other';
    if (find(profile, 'error_page', {}, heals)) kind = 'error';
    else if (find(profile, 'success_banner', {}, heals)) kind = 'success';
    else if (find(profile, 'confirm_table', {}, heals)) kind = 'confirm';
    else if (table) kind = signedIn ? 'entry' : 'login';
    else if (loginForm) kind = 'login';

    const page = kind === 'entry' ? pageInfo(profile, heals) : null;
    const next = kind === 'entry' ? find(profile, 'next_page', {}, heals) : null;
    const refusal = next ? forbiddenReason(profile, next.element, portalCode, page) : '';
    const result = {
      kind,
      docId: DOC_ID,
      signedIn,
      ready: kind === 'entry',
      rowCount: table ? countRows(table) : 0,
      page,
      hasNext: Boolean(next) && !refusal,
      nextRefused: refusal,
      // Optional profile element that names the sheet on the page (heading etc.).
      sheetText: kind === 'entry' ? textOf(find(profile, 'sheet_code', {}, heals)) : '',
      navigationType: navigationType(),
      validationError: textOf(validation),
      heals: uniqueHeals(heals),
    };
    if (kind === 'login') {
      result.reason = 'You are not signed in to the examination portal in this tab. Sign in there first.';
    } else if (kind !== 'entry') {
      result.reason =
        'No marks entry table on this page. Open the mark sheet you want to fill, then try again.';
    }
    return result;
  }

  /**
   * Which of the given students have a marks field on this page, and what it
   * holds now. `typedHere` marks a value this extension typed into this very
   * page (it is not saved until Save & Next); the marker lives in the DOM, so
   * it survives a restarted or re-injected content script.
   */
  function scanRows({ profile, rows, portalCode }) {
    const heals = [];
    const found = rows.map(({ enrollment }) => {
      const hit = find(profile, 'marks_input', { enrollment, portal_code: portalCode }, heals);
      return hit
        ? { enrollment, found: true, value: currentValue(hit.element), typedHere: hit.element.dataset.mevTyped === '1' }
        : { enrollment, found: false, value: '' };
    });
    return { docId: DOC_ID, rows: found, heals: uniqueHeals(heals) };
  }

  /* --------------------------------------------------------- page write */

  function nativeSetter(element) {
    const proto =
      element.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    return Object.getOwnPropertyDescriptor(proto, 'value').set;
  }

  function fire(element, event) {
    element.dispatchEvent(event);
    return !event.defaultPrevented;
  }

  function focusElement(element) {
    element.focus({ preventScroll: true });
    if (document.activeElement !== element) {
      // Background tabs do not receive real focus; listeners still deserve the event.
      fire(element, new FocusEvent('focus'));
      fire(element, new FocusEvent('focusin', { bubbles: true }));
    }
  }

  function blurElement(element) {
    const hadFocus = document.activeElement === element;
    element.blur();
    if (!hadFocus) {
      fire(element, new FocusEvent('blur'));
      fire(element, new FocusEvent('focusout', { bubbles: true }));
    }
  }

  /**
   * Type a value the way a person would: focus, clear, then per character
   * keydown -> value -> input -> keyup, then change and blur. Values go through
   * the prototype setter so framework-controlled inputs see the change. A page
   * that cancels a keydown (say, a digits-only filter) keeps the character out,
   * and the read-back afterwards reports it.
   */
  async function typeInto(element, text, delayMs) {
    focusElement(element);
    if (element.tagName === 'SELECT') {
      const option = Array.from(element.options).find(
        (o) => sameValue(o.value, text) || sameValue(o.textContent, text),
      );
      element.value = option ? option.value : text;
      fire(element, new Event('input', { bubbles: true }));
      fire(element, new Event('change', { bubbles: true }));
      blurElement(element);
      return;
    }
    const set = nativeSetter(element);
    set.call(element, '');
    fire(element, new InputEvent('input', { bubbles: true, inputType: 'deleteContentBackward' }));
    for (const ch of text) {
      const keyInit = { key: ch, bubbles: true, cancelable: true, composed: true };
      if (fire(element, new KeyboardEvent('keydown', keyInit))) {
        set.call(element, currentValue(element) + ch);
        fire(element, new InputEvent('input', { bubbles: true, data: ch, inputType: 'insertText' }));
      }
      fire(element, new KeyboardEvent('keyup', keyInit));
      if (delayMs > 0) await sleep(delayMs);
    }
    fire(element, new Event('change', { bubbles: true }));
    blurElement(element);
  }

  async function fillRow({ profile, enrollment, value, portalCode, typingDelayMs, index, total }) {
    const started = performance.now();
    const heals = [];
    const hit = find(profile, 'marks_input', { enrollment, portal_code: portalCode }, heals);
    const done = (result) =>
      Object.assign(result, {
        docId: DOC_ID,
        heals: uniqueHeals(heals),
        durationMs: Math.round(performance.now() - started),
      });

    if (!hit) {
      return done({ ok: false, message: `No input on the portal for enrollment ${enrollment}.` });
    }
    const input = hit.element;
    if (input.disabled || input.readOnly) {
      return done({ ok: false, message: `The marks field for ${enrollment} is read-only on the portal.` });
    }

    input.scrollIntoView({ block: 'center', behavior: 'auto' });
    input.dataset.mevTyped = '1'; // typed by the extension, not yet saved (see scanRows)
    await typeInto(input, String(value), Math.max(0, Number(typingDelayMs) || 0));

    const readBack = currentValue(input);
    if (!sameValue(readBack, value)) {
      return done({ ok: false, readBack, message: `Portal shows '${readBack}' after typing '${value}'.` });
    }
    input.classList.add('mev-filled');
    if (total) showStatus({ text: `Filled ${index} of ${total} - ${enrollment}`, done: index, total });
    return done({ ok: true, readBack, message: `${enrollment} set to ${value}.` });
  }

  /* ------------------------------------------------------- the guard */

  /** Words that mark a control which commits, previews or locks the sheet. */
  const COMMIT_WORDS = /\b(submit|preview|final|confirm|lock|freeze|declar)/i;

  function labelsOf(element) {
    const own = element.tagName === 'INPUT' ? element.value || element.getAttribute('value') : element.textContent;
    return [own, element.getAttribute('aria-label'), element.getAttribute('title')]
      .map((text) => L.normalizeText(text))
      .filter(Boolean);
  }

  /** The labels the profile itself gives next_page (`text=` candidates), normalized. */
  function pinnedNextLabels(profile) {
    return ((profile.elements && profile.elements.next_page) || [])
      .map((candidate) => L.parseCandidate(candidate))
      .filter((parsed) => parsed.kind === 'text' && !L.hasTemplate(parsed.body))
      .map((parsed) => L.normalizeText(parsed.body));
  }

  /**
   * What the browser would send when `element` is activated: method, target
   * and the button's own name=value. Two controls with the same key are the
   * same request to the portal, whatever they look like. Empty when the
   * element does not submit or link anywhere.
   */
  function requestKey(element) {
    if (element.tagName === 'A') {
      const href = element.getAttribute('href') || '';
      return href && !/^(#|javascript:)/i.test(href) ? `GET ${element.href}` : '';
    }
    const form = element.form;
    if (!form) return '';
    const type = (element.getAttribute('type') || (element.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase();
    if (type !== 'submit' && type !== 'image') return '';
    const raw = (element.hasAttribute('formaction') ? element.getAttribute('formaction') : form.getAttribute('action')) || '';
    let action;
    try {
      action = new URL(raw, document.baseURI).href; // a missing action is the page itself
    } catch (error) {
      action = raw; // not resolvable (about:blank): compare the attribute as written
    }
    const method = (element.getAttribute('formmethod') || form.getAttribute('method') || 'get').toUpperCase();
    const pair = element.name ? `${element.name}=${element.value}` : '';
    return `${method} ${action} ${pair}`;
  }

  /**
   * Why `element` must not be pressed as Save & Next, or '' when it may be.
   * The extension never presses anything that submits, previews or locks the
   * sheet; a person does. See the header for the rules.
   */
  function forbiddenReason(profile, element, portalCode, page) {
    const vars = { portal_code: portalCode || '' };
    const forbidden = ['preview_submit', 'final_submit'].flatMap((key) =>
      L.matchAny((profile.elements && profile.elements[key]) || [], { root: document, vars }),
    );
    if (forbidden.some((f) => f === element || f.contains(element) || element.contains(f))) {
      return 'it is the Save & Preview / Final Submit control';
    }
    const key = requestKey(element);
    if (key && forbidden.some((f) => requestKey(f) === key)) {
      return 'it sends the same request as Save & Preview / Final Submit';
    }
    const labels = labelsOf(element);
    const pinned = pinnedNextLabels(profile);
    const own = labels[0] || '';
    if (pinned.length && !pinned.includes(own)) {
      return `it reads "${own}", not "${pinned[0]}" as the profile expects`;
    }
    const risky = labels.find((label) => COMMIT_WORDS.test(label) && !pinned.includes(label));
    if (risky) return `it reads "${risky}"`;
    if (page && page.page >= page.of) return `this is the last page (page ${page.page} of ${page.of})`;
    return '';
  }

  /**
   * Press Save & Next. The reply is sent before the click, because the click
   * navigates and would cut the message channel.
   */
  function clickNext({ profile, portalCode }, reply) {
    const heals = [];
    const hit = find(profile, 'next_page', {}, heals);
    if (!hit) {
      reply({ ok: false, message: 'There is no Save & Next control on this page.', heals });
      return;
    }
    const reason = forbiddenReason(profile, hit.element, portalCode, pageInfo(profile));
    if (reason) {
      reply({
        ok: false,
        refused: true,
        message:
          `The extension did not press "next page": ${reason}. It never presses Save & Preview ` +
          'or Final Submit; if this is the right button, fix next_page in the portal profile.',
        heals: uniqueHeals(heals),
      });
      return;
    }
    reply({ ok: true, docId: DOC_ID, heals: uniqueHeals(heals) });
    window.setTimeout(() => hit.element.click(), 30);
  }

  /** Point the person at Save & Preview without pressing it. */
  function highlightSubmit({ profile }) {
    const hit = find(profile, 'preview_submit', {});
    if (!hit) return { ok: false, message: 'No preview button on this page.' };
    hit.element.scrollIntoView({ block: 'center' });
    hit.element.classList.add('mev-highlight');
    return {
      ok: true,
      message:
        'The sheet is filled. Click "Save & Preview", check it, then submit yourself. ' +
        'The extension will not click Final Submit.',
    };
  }

  function readReference({ profile }) {
    return {
      reference: textOf(find(profile, 'reference_number', {})),
      submitted: Boolean(find(profile, 'success_banner', {})),
      onConfirmPage: Boolean(find(profile, 'confirm_table', {})),
      portalError: textOf(find(profile, 'validation_error', {})),
    };
  }

  /* ------------------------------------------------------------- router */

  const HANDLERS = {
    CS_PING: () => ({ ok: true, docId: DOC_ID, url: window.location.href }),
    INSPECT_PAGE: inspectPage,
    SCAN_ROWS: scanRows,
    FILL_ROW: fillRow,
    HIGHLIGHT_SUBMIT: (message) => {
      const result = highlightSubmit(message);
      showStatus({ text: 'Filled. Your turn to review and submit.', done: 1, total: 1, tone: 'ok', hideAfterMs: 8000 });
      return result;
    },
    READ_REFERENCE: readReference,
    SHOW_STATUS: (message) => {
      showStatus(message);
      return { ok: true };
    },
  };

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || typeof message.type !== 'string') return false;
    if (message.type === 'CLICK_NEXT') {
      clickNext(message, sendResponse);
      return false;
    }
    const handler = HANDLERS[message.type];
    if (!handler) return false;
    Promise.resolve()
      .then(() => handler(message))
      .then(sendResponse, (error) =>
        sendResponse({ ok: false, error: true, message: (error && error.message) || String(error) }),
      );
    return true;
  });
})();
