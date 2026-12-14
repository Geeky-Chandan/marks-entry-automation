/**
 * Portal profile helpers shared by the service worker, the side panel and the
 * tests (PORTAL_PROFILE_SPEC.md section 1).
 *
 * The backend serves the active profile (`GET /api/extension/profile`, also
 * embedded in `/ping`). This module turns whatever arrives - a ProfileOut row,
 * a bare spec, or nothing at all - into a complete, usable profile: required
 * element keys that are missing fall back to the builtin candidates, exactly as
 * the server-side engine does.
 *
 * Classic script; exposes `globalThis.MarksProfile`.
 */
(function (root) {
  'use strict';

  const BUILTIN_SPEC = Object.freeze({
    schema: 2,
    name: 'Bundled examination portal',
    origin: 'http://localhost:9000',
    paths: {
      login: '/login',
      courses: '/courses',
      entry: '/entry/{portal_code}',
      records: '/records/{portal_code}',
    },
    elements: {
      username_input: ['#username', "input[name='username']", 'label=User ID'],
      password_input: ['#password', "input[type='password']", 'label=Password'],
      login_submit: ['#btn-login', 'text=Sign In', "button[type='submit']"],
      login_error: ['.portal-error'],
      session_marker: [
        '#session-user',
        "xpath=//span[contains(normalize-space(.), 'Logged in as')]",
      ],
      entry_table: ['#marks-table', 'table.grid'],
      entry_row: [
        "tr[data-enrollment='{enrollment}']",
        "xpath=//tr[td[normalize-space()='{enrollment}']]",
      ],
      marks_input: [
        "input[name='marks_{enrollment}']",
        '#marks_{enrollment}',
        "tr[data-enrollment='{enrollment}'] input[type='text']",
        "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']",
      ],
      next_page: ['#btn-save-next', 'text=Save & Next'],
      page_indicator: ['#page-indicator'],
      preview_submit: ['#btn-preview', 'text=Save & Preview'],
      final_submit: ['#btn-final-submit', 'text=Final Submit'],
      confirm_table: ['#confirm-table'],
      success_banner: ['#submission-success'],
      reference_number: ['#reference-number'],
      validation_error: ['#portal-validation-error'],
      records_row: [
        "#records-table tr[data-enrollment='{enrollment}']",
        "xpath=//table[@id='records-table']//tr[td[normalize-space()='{enrollment}']]",
      ],
      records_marks: [
        "#records-table tr[data-enrollment='{enrollment}'] td.marks",
        "xpath=//table[@id='records-table']//tr[td[normalize-space()='{enrollment}']]/td[4]",
      ],
      error_page: ['#portal-server-error', 'text=Service Temporarily Unavailable'],
    },
    flow: { pagination: 'auto', absent_value: 'AB', max_pages: 50 },
  });

  const REQUIRED_KEYS = Object.freeze([
    'username_input',
    'password_input',
    'login_submit',
    'session_marker',
    'entry_table',
    'entry_row',
    'marks_input',
    'preview_submit',
    'final_submit',
  ]);

  /** Element keys the extension must never click; a person does that. */
  const NEVER_CLICK = Object.freeze(['preview_submit', 'final_submit']);

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
  }

  function cleanCandidates(list) {
    if (typeof list === 'string') list = [list];
    if (!Array.isArray(list)) return [];
    return list.map((c) => String(c).trim()).filter(Boolean);
  }

  /**
   * Build a complete profile from a ProfileOut (`{id, name, version, spec}`),
   * a bare spec, or nothing (builtin).
   *
   * @returns {{id: number|null, name: string, version: number, source: string,
   *            origin: string, paths: object, elements: Object<string, string[]>,
   *            flow: object, spec: object}}
   */
  function normalizeProfile(raw) {
    const row = isPlainObject(raw) ? raw : {};
    const spec = isPlainObject(row.spec) ? row.spec : isPlainObject(row.elements) ? row : {};
    const builtin = clone(BUILTIN_SPEC);

    const elements = {};
    const given = isPlainObject(spec.elements) ? spec.elements : {};
    Object.keys(given).forEach((key) => {
      const list = cleanCandidates(given[key]);
      if (list.length) elements[key] = list;
    });
    Object.keys(builtin.elements).forEach((key) => {
      if (!elements[key] && (REQUIRED_KEYS.includes(key) || !spec.elements)) {
        elements[key] = builtin.elements[key];
      }
    });

    const paths = Object.assign({}, builtin.paths, isPlainObject(spec.paths) ? spec.paths : {});
    const flow = Object.assign({}, builtin.flow, isPlainObject(spec.flow) ? spec.flow : {});
    const origin = String(row.origin || spec.origin || builtin.origin).replace(/\/+$/, '');

    return {
      id: row.id === undefined || row.id === null ? null : row.id,
      name: String(row.name || spec.name || builtin.name),
      version: Number(row.version || 1),
      source: String(row.source || (row.spec ? 'server' : 'builtin')),
      origin,
      paths,
      elements,
      flow,
      spec: Object.assign({ schema: 2 }, spec, { origin, paths, elements, flow }),
    };
  }

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function originOf(url) {
    try {
      return new URL(url).origin;
    } catch (error) {
      return '';
    }
  }

  /**
   * The portal code shown by an entry URL, read through the profile's
   * `paths.entry` template (`/entry/{portal_code}` matches `/entry/CS501-IA1`
   * and `/entry/CS501-IA1/save?page=2`). Empty string when the URL is not an
   * entry page.
   */
  function portalCodeFromUrl(profile, url) {
    let parsed;
    try {
      parsed = new URL(url);
    } catch (error) {
      return '';
    }
    const template = (profile && profile.paths && profile.paths.entry) || BUILTIN_SPEC.paths.entry;
    const [pathPart, queryPart] = String(template).split('?');
    if (pathPart.includes('{portal_code}')) {
      const pattern = new RegExp(
        '^' + escapeRegExp(pathPart).replace('\\{portal_code\\}', '([^/?#]+)'),
      );
      const match = parsed.pathname.match(pattern);
      return match ? decodeURIComponent(match[1]) : '';
    }
    if (queryPart && queryPart.includes('{portal_code}')) {
      const param = queryPart.split('&').find((pair) => pair.includes('{portal_code}'));
      const name = param ? param.split('=')[0] : '';
      if (parsed.pathname.startsWith(pathPart) && name) return parsed.searchParams.get(name) || '';
    }
    return '';
  }

  /** True when the URL is the entry page itself (a GET that is safe to reload). */
  function isEntryPageUrl(profile, url, portalCode) {
    try {
      const parsed = new URL(url);
      const expected = new URL(entryUrl(profile, portalCode, parsed.origin));
      return parsed.pathname.replace(/\/+$/, '') === expected.pathname.replace(/\/+$/, '');
    } catch (error) {
      return false;
    }
  }

  /** First page of a sheet: origin + `paths.entry` with the code filled in. */
  function entryUrl(profile, portalCode, origin) {
    const base = String(origin || (profile && profile.origin) || BUILTIN_SPEC.origin).replace(
      /\/+$/,
      '',
    );
    const template = (profile && profile.paths && profile.paths.entry) || BUILTIN_SPEC.paths.entry;
    return base + String(template).replace('{portal_code}', encodeURIComponent(portalCode));
  }

  /** Can the profile build a URL that opens one particular sheet (and read the code back)? */
  function entryCarriesCode(profile) {
    const template = (profile && profile.paths && profile.paths.entry) || BUILTIN_SPEC.paths.entry;
    return String(template).includes('{portal_code}');
  }

  /** Does `text` (a heading, a label) name the sheet `code` as a whole word? */
  function containsCode(text, code) {
    if (!code) return false;
    const pattern = new RegExp(`(^|[^A-Za-z0-9])${escapeRegExp(code)}($|[^A-Za-z0-9])`, 'i');
    return pattern.test(String(text == null ? '' : text));
  }

  /**
   * Which sheet a tab shows, judged by the URL (through `paths.entry`) and
   * otherwise by the optional `sheet_code` element's text. `unknown` means
   * neither names a sheet: the caller must not treat that as a match.
   *
   * @returns {{verdict: 'match'|'mismatch'|'unknown', seen: string}}
   */
  function checkSheet(profile, url, sheetText, expected) {
    if (!expected) return { verdict: 'unknown', seen: '' };
    const fromUrl = portalCodeFromUrl(profile, url);
    if (fromUrl) {
      return { verdict: fromUrl.toLowerCase() === String(expected || '').toLowerCase() ? 'match' : 'mismatch', seen: fromUrl };
    }
    const text = String(sheetText || '').replace(/\s+/g, ' ').trim();
    if (text) return { verdict: containsCode(text, expected) ? 'match' : 'mismatch', seen: text.slice(0, 80) };
    return { verdict: 'unknown', seen: '' };
  }

  root.MarksProfile = Object.freeze({
    BUILTIN_SPEC,
    REQUIRED_KEYS,
    NEVER_CLICK,
    normalizeProfile,
    portalCodeFromUrl,
    isEntryPageUrl,
    entryUrl,
    entryCarriesCode,
    containsCode,
    checkSheet,
    originOf,
  });
})(globalThis);
