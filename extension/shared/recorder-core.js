/**
 * Recorder core: pure functions behind Teach mode.
 *
 * The person clicks an element on their portal; this module turns that element
 * into an ordered list of locator candidates (PORTAL_PROFILE_SPEC.md 1.2),
 * most stable first:
 *
 *   1. #id                 unless the id looks generated (long digit/hex runs,
 *                          letter-digit soup like `btn-preview-k3j9`)
 *   2. [name=...]          same randomness rule
 *   3. [data-*=...]        stable data attributes, also as a row scope
 *                          (`tr[data-enrollment='{enrollment}'] input[type='text']`)
 *   4. [aria-label=...]
 *   5. label=...           the control's <label>
 *   6. text=...            buttons and links by their visible text or value
 *   7. xpath=//tr[td[normalize-space()='{enrollment}']]//input...
 *                          structural, anchored on the enrollment cell
 *   8. fallbacks           placeholder=, tag.class, text-anchored and
 *                          id-anchored structural XPath
 *
 * The enrollment number and the portal code are templated out of attribute
 * values and of the URL path, so one recording works for every student and
 * every sheet. Every candidate is verified against the live document before
 * it is offered, and a per-student candidate must also land in the matching
 * row for other students.
 *
 * Name heuristics cannot spot every generated id (`btn-preview-qhxv` looks
 * like a word). When the caller passes `secondLoad` - the ids and names of an
 * independent fresh load of the same page - an id or name that is missing
 * there is treated as generated, whatever it looks like.
 *
 * Needs `MarksLocators` (shared/locators.js). Classic script; exposes
 * `globalThis.MarksRecorderCore`. buildProfile() needs no DOM and also runs in
 * the service worker.
 */
(function (root) {
  'use strict';

  /** Teach mode steps, in the order the overlay asks for them. */
  const STEPS = Object.freeze([
    {
      key: 'marks_input',
      title: "Click any student's marks box",
      hint: 'Teaches the marks field, the student row and the entry table.',
      optional: false,
    },
    {
      key: 'next_page',
      title: 'Click "Save & Next"',
      hint: 'Skip this if the sheet has a single page. Nothing is saved while recording.',
      optional: true,
    },
    {
      key: 'preview_submit',
      title: 'Click "Save & Preview"',
      hint: 'Recorded so the extension knows never to press it. Nothing is submitted.',
      optional: false,
    },
    {
      key: 'session_marker',
      title: 'Click the text that shows the signed-in user',
      hint: 'Lets the extension notice when the portal session has expired.',
      optional: false,
    },
  ]);

  const TEMPLATE = /\{(enrollment|portal_code)\}/g;
  const CLICKABLE_TAGS = ['BUTTON', 'A'];
  const CLICKABLE_INPUTS = ['submit', 'button', 'reset'];
  const OWN_CLASS = /^mev-/;

  function L() {
    const locators = root.MarksLocators;
    if (!locators) throw new Error('MarksLocators (shared/locators.js) must be loaded first.');
    return locators;
  }

  /* ---------------------------------------------------------- randomness */

  /**
   * Does an id/name/class look machine-generated (different on every page
   * load)? Placeholders are ignored, so `marks_{enrollment}` is stable.
   */
  function looksRandom(token) {
    const text = String(token == null ? '' : token).replace(TEMPLATE, '');
    if (!text.trim()) return false;
    if (/\d{5,}/.test(text)) return true; // ember12345, ctl00_123456
    const hex = text.match(/[0-9a-f]{6,}/gi) || [];
    if (hex.some((run) => /\d/.test(run) && /[a-f]/i.test(run))) return true; // f_8c1e9a2b, uuids
    if (/^:r[0-9a-z]+:$/i.test(text) || /^ember\d+$/i.test(text)) return true; // React useId, Ember
    return text.split(/[-_:.\s]+/).some((part) => {
      const digits = (part.match(/\d/g) || []).length;
      return part.length >= 4 && digits >= 2 && /[a-z]\d+[a-z]/i.test(part); // k3j9, x8k2q9
    });
  }

  /* ----------------------------------------------------------- templating */

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  /** Replace the enrollment and portal code inside a value with their placeholders. */
  function templatize(value, ctx) {
    let out = String(value == null ? '' : value);
    const context = ctx || {};
    // Longest first, so a portal code that contains the enrollment still works.
    const pairs = [
      ['{enrollment}', context.enrollment],
      ['{portal_code}', context.portalCode],
    ]
      .filter(([, raw]) => raw && String(raw).length >= 2)
      .sort((a, b) => String(b[1]).length - String(a[1]).length);
    pairs.forEach(([placeholder, raw]) => {
      out = out.replace(new RegExp(escapeRegExp(raw), 'g'), placeholder);
    });
    return out;
  }

  function safeDecode(text) {
    try {
      return decodeURIComponent(text);
    } catch (error) {
      return text;
    }
  }

  /**
   * The sheet's address as a `paths.entry` template:
   *   `/entry/CS501-IA1?page=2`                -> `/entry/{portal_code}`
   *   `/marks/entry.aspx?sheet=CS501-IA1&p=2`  -> `/marks/entry.aspx?sheet={portal_code}`
   * The code is looked for in the path first, then in the query; other query
   * parameters (page numbers, view state) are dropped. Without the code the
   * bare path comes back, and the caller must not treat it as a sheet URL.
   */
  function pathTemplate(url, portalCode) {
    let parsed = null;
    try {
      parsed = new URL(url);
    } catch (error) {
      parsed = null;
    }
    const pathname = parsed ? parsed.pathname : String(url || '').split(/[?#]/)[0];
    if (!portalCode) return pathname;
    const isCode = (part) => part === portalCode || safeDecode(part) === portalCode;
    const segments = pathname.split('/');
    if (segments.some(isCode)) {
      return segments
        .map((part) => (isCode(part) ? '{portal_code}' : part))
        .join('/')
        .replace(/(\/\{portal_code\}).*$/, '$1');
    }
    if (parsed) {
      for (const [name, value] of parsed.searchParams) {
        if (value === portalCode) return `${pathname}?${encodeURIComponent(name)}={portal_code}`;
      }
    }
    return pathname;
  }

  /**
   * The sheet code shown by a URL: through the profile's entry template when
   * it matches, otherwise the last path segment that looks like a code.
   */
  function guessPortalCode(url, profile) {
    const helper = root.MarksProfile;
    if (helper && profile) {
      const code = helper.portalCodeFromUrl(profile, url);
      if (code) return code;
    }
    let parsed;
    try {
      parsed = new URL(url);
    } catch (error) {
      return '';
    }
    for (const value of parsed.searchParams.values()) {
      if (/^[A-Z0-9][A-Z0-9_-]{3,}$/i.test(value) && /\d/.test(value) && /[A-Z]/i.test(value)) {
        return value;
      }
    }
    const parts = parsed.pathname.split('/').filter(Boolean).map(decodeURIComponent);
    for (let i = parts.length - 1; i >= 0; i -= 1) {
      if (/\d/.test(parts[i]) && /[A-Z]/i.test(parts[i]) && parts[i].length >= 4) return parts[i];
    }
    return '';
  }

  /** Visible text of an element, whitespace-collapsed (original case). */
  function cleanText(text) {
    return String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
  }

  function rowOf(element) {
    return element && element.closest ? element.closest('tr') : null;
  }

  /**
   * The enrollment number of the row an element sits in: the cell whose text
   * also appears in the element's name/id, else the code-like cell
   * (letters/digits, at least 5 characters, mostly digits).
   */
  function detectEnrollment(element) {
    const row = rowOf(element);
    if (!row) return '';
    const cells = Array.from(row.children)
      .filter((cell) => !cell.querySelector('input, select, textarea, button'))
      .map((cell) => cleanText(cell.textContent))
      .filter((text) => /^[A-Z0-9][A-Z0-9/_-]{3,}$/i.test(text) && /\d/.test(text));
    const attrs = [element.getAttribute('name'), element.id]
      .concat(Array.from(row.attributes).map((a) => a.value))
      .filter(Boolean)
      .join(' ');
    const inAttrs = cells.find((text) => attrs.includes(text));
    if (inAttrs) return inAttrs;
    const scored = cells
      .map((text) => ({ text, digits: (text.match(/\d/g) || []).length }))
      .filter((c) => c.text.length >= 5 && c.digits / c.text.length >= 0.5)
      .sort((a, b) => b.digits - a.digits);
    return scored.length ? scored[0].text : '';
  }

  /* ------------------------------------------------- candidate formatting */

  /** CSS string literal of a templated value: escapes the literal parts only. */
  function cssValue(templated) {
    const { escapeCssString } = L();
    return (
      "'" +
      String(templated)
        .split(/(\{(?:enrollment|portal_code)\})/)
        .map((part, i) => (i % 2 ? part : escapeCssString(part, "'")))
        .join('') +
      "'"
    );
  }

  function attrSelector(tag, attr, templated) {
    return `${tag}[${attr}=${cssValue(templated)}]`;
  }

  function idSelector(element, templated) {
    if (/^[A-Za-z_][\w-]*$/.test(templated.replace(TEMPLATE, 'x'))) return '#' + templated;
    return attrSelector(element.tagName.toLowerCase(), 'id', templated);
  }

  function typeSuffix(element) {
    const type = element.getAttribute('type');
    return type ? `[type=${cssValue(type)}]` : '';
  }

  function xpathTypePredicate(element) {
    const type = element.getAttribute('type');
    return type ? `[@type=${L().xpathLiteral(type)}]` : '';
  }

  function isClickable(element) {
    if (CLICKABLE_TAGS.includes(element.tagName)) return true;
    if (element.tagName === 'INPUT') {
      return CLICKABLE_INPUTS.includes((element.getAttribute('type') || '').toLowerCase());
    }
    const role = element.getAttribute('role');
    return role === 'button' || role === 'link';
  }

  function stableClasses(element) {
    return Array.from(element.classList).filter(
      (name) => !OWN_CLASS.test(name) && !looksRandom(name),
    );
  }

  function labelFor(element) {
    const labels = element.labels ? Array.from(element.labels) : [];
    if (!labels.length) return '';
    const copy = labels[0].cloneNode(true);
    copy.querySelectorAll('input, select, textarea').forEach((node) => node.remove());
    return cleanText(copy.textContent).replace(/[\s:*]+$/, '');
  }

  /** Index of `element` among same-tag siblings (1-based), or 0 when it is the only one. */
  function siblingIndex(element) {
    const parent = element.parentElement;
    if (!parent) return 0;
    const same = Array.from(parent.children).filter((c) => c.tagName === element.tagName);
    return same.length > 1 ? same.indexOf(element) + 1 : 0;
  }

  /** XPath steps from `ancestor` (exclusive) down to `element`. */
  function relativeSteps(ancestor, element) {
    const steps = [];
    for (let node = element; node && node !== ancestor; node = node.parentElement) {
      const index = siblingIndex(node);
      steps.unshift(node.tagName.toLowerCase() + (index ? `[${index}]` : ''));
    }
    return steps;
  }

  /** The enrollment cell of the element's row, if the row has one. */
  function enrollmentCell(element, enrollment) {
    const row = rowOf(element);
    if (!row || !enrollment) return null;
    return (
      Array.from(row.querySelectorAll('td, th')).find(
        (cell) => cleanText(cell.textContent) === enrollment,
      ) || null
    );
  }

  /* ------------------------------------------------------- verification */

  function resolvesTo(candidate, element, vars, doc) {
    const hit = L().resolve([candidate], { vars, root: doc });
    return hit.element === element;
  }

  /**
   * A per-student candidate must carry `{enrollment}` and, for up to three
   * other students on the page, land inside that student's row.
   */
  function generalizes(candidate, element, ctx) {
    if (!L().hasTemplate(candidate)) return false;
    const row = rowOf(element);
    const table = row && row.closest('table');
    if (!table) return true;
    const others = Array.from(table.querySelectorAll('tr'))
      .filter((tr) => tr !== row)
      .map((tr) => ({ tr, enrollment: detectEnrollment(tr.querySelector('input, select, textarea') || tr.firstElementChild) }))
      .filter((o) => o.enrollment && o.enrollment !== ctx.enrollment)
      .slice(0, 3);
    return others.every(({ tr, enrollment }) => {
      const hit = L().resolve([candidate], {
        vars: { enrollment, portal_code: ctx.portalCode },
        root: ctx.doc,
      });
      return Boolean(hit.element) && (hit.element === tr || tr.contains(hit.element));
    });
  }

  /* ------------------------------------------------------- generation */

  /**
   * The ids and names on a page, for `ctx.secondLoad` (see the header).
   * @param {Document} doc  an independently loaded copy of the page
   */
  function pageTokens(doc) {
    return {
      ids: new Set(Array.from(doc.querySelectorAll('[id]'), (el) => el.id)),
      names: new Set(Array.from(doc.querySelectorAll('[name]'), (el) => el.getAttribute('name'))),
    };
  }

  /** Stable = does not look generated and, when known, also exists on a second load. */
  function stable(kind, value, ctx) {
    if (looksRandom(templatize(value, ctx))) return false;
    return !ctx.secondLoad || ctx.secondLoad[kind].has(value);
  }

  function rawCandidates(element, ctx) {
    const tag = element.tagName.toLowerCase();
    const out = [];
    const add = (candidate, strategy) => out.push({ candidate, strategy });
    const tpl = (value) => templatize(value, ctx);

    if (element.id && stable('ids', element.id, ctx)) add(idSelector(element, tpl(element.id)), 'id');

    const name = element.getAttribute('name');
    if (name && stable('names', name, ctx)) add(attrSelector(tag, 'name', tpl(name)), 'name');

    Array.from(element.attributes)
      .filter((a) => a.name.startsWith('data-') && !a.name.startsWith('data-mev') && a.value)
      .filter((a) => !looksRandom(tpl(a.value)))
      .forEach((a) => add(attrSelector(tag, a.name, tpl(a.value)), 'data'));

    const row = rowOf(element);
    if (row && row !== element) {
      Array.from(row.attributes)
        .filter((a) => a.name.startsWith('data-') && tpl(a.value).includes('{enrollment}'))
        .forEach((a) =>
          add(`${attrSelector('tr', a.name, tpl(a.value))} ${tag}${typeSuffix(element)}`, 'data-row'),
        );
    }

    const aria = element.getAttribute('aria-label');
    if (aria && !looksRandom(tpl(aria))) add(attrSelector(tag, 'aria-label', tpl(aria)), 'aria');

    const label = labelFor(element);
    if (label && !label.includes('{') && !looksRandom(label)) add('label=' + label, 'label');

    if (isClickable(element)) {
      const text = cleanText(element.tagName === 'INPUT' ? element.value : element.textContent);
      if (text && text.length <= 40 && !looksRandom(tpl(text)) && !tpl(text).includes('{')) {
        add('text=' + text, 'text');
      }
    }

    const cell = enrollmentCell(element, ctx.enrollment);
    if (cell && row !== element) {
      const anchor = `//tr[td[normalize-space()='{enrollment}']]`;
      add(`xpath=${anchor}//${tag}${xpathTypePredicate(element)}`, 'xpath-row');
      add(`xpath=(${anchor}//${tag})[${Array.from(row.querySelectorAll(tag)).indexOf(element) + 1}]`, 'xpath-row');
    }
    if (cell && row === element) {
      add(`xpath=//tr[td[normalize-space()='{enrollment}']]`, 'xpath-row');
    }

    const placeholder = element.getAttribute('placeholder');
    if (placeholder && !looksRandom(tpl(placeholder))) add('placeholder=' + placeholder, 'placeholder');

    const classes = stableClasses(element);
    if (classes.length) add(tag + classes.map((c) => '.' + L().escapeCssIdent(c, true)).join(''), 'class');

    const parent = element.parentElement;
    if (parent && !isClickable(element)) {
      const own = cleanText(
        Array.from(parent.childNodes)
          .filter((n) => n.nodeType === 3)
          .map((n) => n.textContent)
          .join(' '),
      );
      const phrase = own.split(/[|:]/)[0].trim().slice(0, 40);
      if (phrase.length >= 3 && !/\d{3,}/.test(phrase)) {
        add(
          `xpath=//*[text()[contains(normalize-space(.), ${L().xpathLiteral(phrase)})]]/${tag}`,
          'xpath-text',
        );
      }
    }

    for (let node = element.parentElement; node && node.tagName !== 'HTML'; node = node.parentElement) {
      if (node.id && stable('ids', node.id, ctx)) {
        add(`xpath=//*[@id=${L().xpathLiteral(node.id)}]/${relativeSteps(node, element).join('/')}`, 'xpath-anchor');
        break;
      }
    }
    return out;
  }

  /**
   * Ranked, verified candidates for one element.
   *
   * @param {Element} element  the element the person clicked
   * @param {{enrollment?: string, portalCode?: string, perRow?: boolean, doc?: Document,
   *          secondLoad?: {ids: Set<string>, names: Set<string>}}} ctx
   * @returns {Array<{candidate: string, strategy: string}>}
   */
  function candidatesFor(element, ctx) {
    const context = Object.assign({ doc: element.ownerDocument }, ctx || {});
    const vars = { enrollment: context.enrollment, portal_code: context.portalCode };
    const seen = new Set();
    return rawCandidates(element, context).filter(({ candidate }) => {
      if (seen.has(candidate)) return false;
      seen.add(candidate);
      if (!resolvesTo(candidate, element, vars, context.doc)) return false;
      // Page-level elements may vary by sheet ({portal_code}) but never by student.
      return context.perRow
        ? generalizes(candidate, element, context)
        : !candidate.includes('{enrollment}');
    });
  }

  /** Candidates for the table that holds the marks rows (no templates: entry_table is per page). */
  function tableCandidates(table, ctx) {
    const doc = (ctx && ctx.doc) || table.ownerDocument;
    const list = candidatesFor(table, Object.assign({}, ctx, { doc, perRow: false, enrollment: '' }));
    const structural = "xpath=(//table[.//tr[td][.//input[@type='text']]])[1]";
    if (resolvesTo(structural, table, {}, doc) && !list.some((c) => c.candidate === structural)) {
      list.push({ candidate: structural, strategy: 'xpath-structure' });
    }
    return list;
  }

  /**
   * Everything one Teach-mode click yields. The marks box also teaches the row
   * and the table around it.
   *
   * @returns {{key: string, enrollment: string, portalCode: string,
   *            elements: Object<string, Array<{candidate: string, strategy: string}>>}}
   */
  function captureStep(key, element, ctx) {
    const context = Object.assign({ doc: element.ownerDocument }, ctx || {});
    const elements = {};
    let enrollment = context.enrollment || '';
    if (key === 'marks_input') {
      enrollment = enrollment || detectEnrollment(element);
      const rowCtx = Object.assign({}, context, { enrollment, perRow: true });
      elements.marks_input = candidatesFor(element, rowCtx);
      const row = rowOf(element);
      if (row) elements.entry_row = candidatesFor(row, rowCtx);
      const table = row && row.closest('table');
      if (table) elements.entry_table = tableCandidates(table, context);
    } else {
      elements[key] = candidatesFor(element, Object.assign({}, context, { perRow: false, enrollment }));
    }
    return { key, enrollment, portalCode: context.portalCode || '', elements };
  }

  /* -------------------------------------------------------- profile build */

  function originOf(url) {
    try {
      return new URL(url).origin;
    } catch (error) {
      return '';
    }
  }

  /**
   * Turn a recording into a portal profile spec. Recorded candidates go first;
   * the base profile's candidates stay behind them as fallbacks, so teaching
   * one element never loses what already worked.
   *
   * The profile must be able to tell sheets apart: `paths.entry` has to carry
   * `{portal_code}`, because the extension checks every page against the
   * run's sheet through it and opens sheets with it. A recording whose page
   * address does not show the sheet code keeps the base profile's entry path
   * only when it was made on that same portal; otherwise building fails with
   * an explanation instead of producing a profile that silently accepts any
   * sheet.
   *
   * @param {{origin: string, entryPath?: string,
   *          elements: Object<string, Array<{candidate: string}>|string[]>}} recording
   * @param {object} baseSpec  the active profile spec (or the builtin)
   * @param {{name?: string}} [options]
   */
  function buildProfile(recording, baseSpec, options) {
    const base = JSON.parse(JSON.stringify(baseSpec || {}));
    const spec = Object.assign({ schema: 2 }, base);
    spec.schema = 2;
    spec.name = (options && options.name) || spec.name || 'Recorded portal';
    if (recording.origin) spec.origin = recording.origin;
    spec.paths = Object.assign({}, base.paths || {});
    const entryPath = recording.entryPath || '';
    const samePortal = !recording.origin || !base.origin || originOf(recording.origin) === originOf(base.origin);
    if (entryPath.includes('{portal_code}')) {
      spec.paths.entry = entryPath;
    } else if (!samePortal || !String(spec.paths.entry || '').includes('{portal_code}')) {
      throw new Error(
        `The address of the recorded page (${entryPath || 'unknown'}) does not show the sheet code, so a ` +
          'profile built from it could not tell one sheet from another. Open the sheet through a link whose ' +
          'address contains its code (for example /entry/CS501-IA1 or ?sheet=CS501-IA1) and record again.',
      );
    }
    spec.elements = Object.assign({}, base.elements || {});
    Object.keys(recording.elements || {}).forEach((key) => {
      const recorded = (recording.elements[key] || []).map((c) => (typeof c === 'string' ? c : c.candidate));
      if (!recorded.length) return;
      const previous = Array.isArray(spec.elements[key]) ? spec.elements[key] : [];
      spec.elements[key] = Array.from(new Set(recorded.concat(previous)));
    });
    spec.flow = Object.assign({ pagination: 'auto', absent_value: 'AB', max_pages: 50 }, base.flow || {});
    return spec;
  }

  root.MarksRecorderCore = Object.freeze({
    STEPS,
    looksRandom,
    templatize,
    pathTemplate,
    guessPortalCode,
    detectEnrollment,
    pageTokens,
    candidatesFor,
    tableCandidates,
    captureStep,
    buildProfile,
  });
})(globalThis);
