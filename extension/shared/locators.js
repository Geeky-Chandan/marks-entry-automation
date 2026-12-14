/**
 * Locator engine: the DOM implementation of PORTAL_PROFILE_SPEC.md section 1.2.
 *
 * A portal profile describes every element as an ordered list of candidates.
 * The first candidate that matches at least one attached element wins; using
 * any later candidate is a "heal" and is reported so the profile can be fixed.
 *
 *   #id, tr[x='y'] input   CSS (default)           -> querySelectorAll
 *   xpath=//...            XPath 1.0               -> document.evaluate
 *   text=Save & Next       clickable by text/value -> scan buttons, links, inputs
 *   label=User ID          control of a <label>    -> label.control / aria-label
 *   placeholder=...        input by placeholder    -> scan inputs and textareas
 *
 * Templates `{enrollment}` and `{portal_code}` are substituted before
 * resolution, escaped for the context they land in: CSS strings get `\'`,
 * CSS identifiers get CSS escapes, XPath string literals become concat() when
 * the value contains a quote.
 *
 * Plain classic script with no dependencies: it is a content script, a
 * <script> in extension pages and tests, and a side-effect import in the
 * module service worker. Everything hangs off `globalThis.MarksLocators`.
 */
(function (root) {
  'use strict';

  const KINDS = ['xpath', 'text', 'label', 'placeholder', 'css'];
  const PLACEHOLDER = /\{(enrollment|portal_code)\}/g;
  const PLACEHOLDER_AT = /\{(enrollment|portal_code)\}/y;
  const CLICKABLE =
    'button, a, input[type="submit"], input[type="button"], input[type="reset"], ' +
    '[role="button"], [role="link"]';
  const TEXT_CONTROLS = 'input, textarea, select';

  /* ------------------------------------------------------------ parsing */

  /** Split a candidate into its kind and body. Bare `//...` is XPath, as in Playwright. */
  function parseCandidate(candidate) {
    const text = String(candidate == null ? '' : candidate).trim();
    for (const kind of KINDS) {
      if (text.startsWith(kind + '=')) return { kind, body: text.slice(kind.length + 1) };
    }
    if (text.startsWith('//') || text.startsWith('(//')) return { kind: 'xpath', body: text };
    return { kind: 'css', body: text };
  }

  function hasTemplate(candidate) {
    PLACEHOLDER.lastIndex = 0;
    return PLACEHOLDER.test(String(candidate));
  }

  /** Lower-cased, whitespace-collapsed text, the comparison form for text=, label=, placeholder=. */
  function normalizeText(value) {
    return String(value == null ? '' : value).replace(/\s+/g, ' ').trim().toLowerCase();
  }

  /* ----------------------------------------------------------- escaping */

  /** Escape a value for use inside a CSS string delimited by `quote`. */
  function escapeCssString(value, quote) {
    const q = quote === '"' ? '"' : "'";
    return String(value)
      .replace(/\\/g, '\\\\')
      .replace(q === "'" ? /'/g : /"/g, '\\' + q)
      .replace(/\n/g, '\\a ');
  }

  /**
   * Escape a value for use inside a CSS identifier (`#marks_{enrollment}`).
   * Letters, digits, `-`, `_` and non-ASCII pass through; a digit at the very
   * start of an identifier becomes a code-point escape.
   */
  function escapeCssIdent(value, atIdentStart) {
    let out = '';
    const text = String(value);
    for (let i = 0; i < text.length; i += 1) {
      const ch = text[i];
      const code = ch.charCodeAt(0);
      const first = atIdentStart && out === '';
      if (first && /[0-9]/.test(ch)) {
        out += '\\' + code.toString(16) + ' ';
      } else if (/[A-Za-z0-9_-]/.test(ch) || code >= 0x80) {
        out += ch;
      } else if (code < 0x20 || code === 0x7f) {
        out += '\\' + code.toString(16) + ' ';
      } else {
        out += '\\' + ch;
      }
    }
    return out;
  }

  /** An XPath 1.0 string literal for any value, using concat() when it holds both quote kinds. */
  function xpathLiteral(value) {
    const text = String(value);
    if (!text.includes("'")) return "'" + text + "'";
    if (!text.includes('"')) return '"' + text + '"';
    const parts = text.split("'").map((part) => "'" + part + "'");
    return 'concat(' + parts.join(', "\'", ') + ')';
  }

  /* ---------------------------------------------------------- templating */

  function lookup(vars, name) {
    const value = vars ? vars[name] : undefined;
    return value === undefined || value === null || value === '' ? null : String(value);
  }

  function substituteRaw(text, vars) {
    let missing = false;
    const out = String(text).replace(PLACEHOLDER, (_m, name) => {
      const value = lookup(vars, name);
      if (value === null) missing = true;
      return value === null ? '' : value;
    });
    return missing ? null : out;
  }

  function templateCss(body, vars) {
    let out = '';
    let quote = null;
    for (let i = 0; i < body.length; ) {
      const ch = body[i];
      if (ch === '\\') {
        out += body.slice(i, i + 2);
        i += 2;
        continue;
      }
      PLACEHOLDER_AT.lastIndex = i;
      const match = PLACEHOLDER_AT.exec(body);
      if (match) {
        const value = lookup(vars, match[1]);
        if (value === null) return null;
        if (quote) {
          out += escapeCssString(value, quote);
        } else {
          const prev = out[out.length - 1];
          const atStart = !prev || /[#.\s>+~,(\[]/.test(prev);
          out += escapeCssIdent(value, atStart);
        }
        i += match[0].length;
        continue;
      }
      if (ch === '"' || ch === "'") {
        if (!quote) quote = ch;
        else if (quote === ch) quote = null;
      }
      out += ch;
      i += 1;
    }
    return out;
  }

  function templateXpath(body, vars) {
    let missing = false;
    const literal = /'[^']*'|"[^"]*"/g;
    const fill = (segment, inLiteral) => {
      if (inLiteral) {
        const inner = substituteRaw(segment.slice(1, -1), vars);
        if (inner === null) {
          missing = true;
          return segment;
        }
        return hasTemplate(segment) ? xpathLiteral(inner) : segment;
      }
      // A placeholder outside quotes can only sensibly mean a string value.
      return segment.replace(PLACEHOLDER, (_m, name) => {
        const value = lookup(vars, name);
        if (value === null) {
          missing = true;
          return '';
        }
        return xpathLiteral(value);
      });
    };
    let out = '';
    let last = 0;
    let match;
    while ((match = literal.exec(body)) !== null) {
      out += fill(body.slice(last, match.index), false);
      out += fill(match[0], true);
      last = match.index + match[0].length;
    }
    out += fill(body.slice(last), false);
    return missing ? null : out;
  }

  /**
   * Substitute `{enrollment}` / `{portal_code}` in one candidate, escaped for
   * its kind. Returns the full candidate (prefix included), or null when the
   * candidate needs a value that `vars` does not provide.
   */
  function applyTemplate(candidate, vars) {
    const { kind, body } = parseCandidate(candidate);
    if (!hasTemplate(body)) return String(candidate).trim();
    let filled;
    if (kind === 'css') filled = templateCss(body, vars);
    else if (kind === 'xpath') filled = templateXpath(body, vars);
    else filled = substituteRaw(body, vars);
    if (filled === null) return null;
    return kind === 'css' ? filled : kind + '=' + filled;
  }

  /* ---------------------------------------------------------- resolution */

  function ownerDocument(scope) {
    return scope.nodeType === 9 ? scope : scope.ownerDocument;
  }

  function isElement(node) {
    return Boolean(node) && node.nodeType === 1;
  }

  function visibleText(element) {
    if (element.tagName === 'INPUT') return element.value || element.getAttribute('value') || '';
    return element.textContent || '';
  }

  function queryCss(scope, body) {
    return Array.from(scope.querySelectorAll(body));
  }

  function queryXpath(scope, body) {
    const doc = ownerDocument(scope);
    const result = doc.evaluate(body, scope, null, 7 /* ORDERED_NODE_SNAPSHOT_TYPE */, null);
    const nodes = [];
    for (let i = 0; i < result.snapshotLength; i += 1) {
      const node = result.snapshotItem(i);
      if (isElement(node)) nodes.push(node);
    }
    return nodes;
  }

  function queryText(scope, body) {
    const wanted = normalizeText(body);
    return Array.from(scope.querySelectorAll(CLICKABLE)).filter(
      (el) => normalizeText(visibleText(el)) === wanted,
    );
  }

  function controlForLabel(label) {
    if (label.control) return label.control;
    const forId = label.getAttribute('for');
    if (forId) return ownerDocument(label).getElementById(forId);
    return label.querySelector(TEXT_CONTROLS);
  }

  function labelText(label) {
    // Ignore the text of a nested control and decorations like "User ID *:".
    const clone = label.cloneNode(true);
    clone.querySelectorAll(TEXT_CONTROLS).forEach((node) => node.remove());
    return normalizeText(clone.textContent).replace(/[\s:*]+$/, '');
  }

  /** Exact (normalized) matches first, then containment, as Playwright's get_by_label does. */
  function rankedMatches(items, wanted, textOf) {
    const exact = [];
    const partial = [];
    items.forEach((item) => {
      const text = textOf(item);
      if (!text) return;
      if (text === wanted) exact.push(item);
      else if (text.includes(wanted)) partial.push(item);
    });
    return exact.concat(partial);
  }

  function queryLabel(scope, body) {
    const wanted = normalizeText(body).replace(/[\s:*]+$/, '');
    const fromLabels = rankedMatches(Array.from(scope.querySelectorAll('label')), wanted, labelText)
      .map(controlForLabel)
      .filter(isElement);
    const fromAria = rankedMatches(
      Array.from(scope.querySelectorAll('[aria-label]')),
      wanted,
      (el) => normalizeText(el.getAttribute('aria-label')),
    );
    return unique(fromLabels.concat(fromAria));
  }

  function queryPlaceholder(scope, body) {
    const wanted = normalizeText(body);
    return rankedMatches(
      Array.from(scope.querySelectorAll('input[placeholder], textarea[placeholder]')),
      wanted,
      (el) => normalizeText(el.getAttribute('placeholder')),
    );
  }

  function unique(elements) {
    return Array.from(new Set(elements));
  }

  const QUERIES = {
    css: queryCss,
    xpath: queryXpath,
    text: queryText,
    label: queryLabel,
    placeholder: queryPlaceholder,
  };

  /**
   * Every element one (already templated) candidate matches, in document
   * order. Throws on a malformed CSS/XPath expression.
   */
  function queryAll(scope, candidate) {
    const { kind, body } = parseCandidate(candidate);
    if (!body) return [];
    return QUERIES[kind](scope, body);
  }

  /**
   * Resolve an ordered candidate list.
   *
   * @param {string[]} candidates  ordered candidates (templates allowed)
   * @param {object}   [options]
   * @param {object}   [options.vars]  values for {enrollment} / {portal_code}
   * @param {Node}     [options.root]  document or element to search in
   * @param {string}   [options.key]   element key, echoed back for heal reports
   * @returns {{element: Element|null, elements: Element[], index: number,
   *            candidate: string|null, selector: string|null, healed: boolean,
   *            key: string|null, tried: Array<{candidate: string, error?: string}>}}
   */
  function resolve(candidates, options) {
    const opts = options || {};
    const scope = opts.root || root.document;
    const tried = [];
    const list = Array.isArray(candidates) ? candidates : [];
    for (let index = 0; index < list.length; index += 1) {
      const candidate = list[index];
      const selector = applyTemplate(candidate, opts.vars);
      if (selector === null) {
        tried.push({ candidate, error: 'missing template value' });
        continue;
      }
      let elements;
      try {
        elements = queryAll(scope, selector);
      } catch (error) {
        tried.push({ candidate, error: (error && error.message) || String(error) });
        continue;
      }
      tried.push({ candidate });
      if (elements.length) {
        return {
          element: elements[0],
          elements,
          index,
          candidate,
          selector,
          healed: index > 0,
          key: opts.key || null,
          tried,
        };
      }
    }
    return {
      element: null,
      elements: [],
      index: -1,
      candidate: null,
      selector: null,
      healed: false,
      key: opts.key || null,
      tried,
    };
  }

  /** Every element any candidate of the list matches (used for the never-click guard). */
  function matchAny(candidates, options) {
    const opts = options || {};
    const scope = opts.root || root.document;
    const found = [];
    (Array.isArray(candidates) ? candidates : []).forEach((candidate) => {
      const selector = applyTemplate(candidate, opts.vars);
      if (selector === null) return;
      try {
        found.push(...queryAll(scope, selector));
      } catch (error) {
        /* a malformed candidate simply matches nothing */
      }
    });
    return unique(found);
  }

  /** The heal record reported in event meta: `{element, candidate, index}`. */
  function healRecord(result) {
    if (!result || !result.healed) return null;
    return { element: result.key, candidate: result.candidate, index: result.index };
  }

  const api = {
    parseCandidate,
    hasTemplate,
    normalizeText,
    escapeCssString,
    escapeCssIdent,
    xpathLiteral,
    applyTemplate,
    queryAll,
    resolve,
    matchAny,
    healRecord,
  };

  root.MarksLocators = Object.freeze(api);
})(globalThis);
