"""Self-healing element lookup for portal profiles.

Every profile element is an ordered list of locator candidates (spec 1.2).
LocatorResolver turns a candidate into a Playwright locator, tries them in
order and returns the first that matches an element on the page. Using any
candidate other than the first is a *heal*: the page changed, but a fallback
still found the element. Heals are reported through `on_heal` (at most once
per element per page load, so a 60-row sheet does not produce 60 events) and
end up in the run's telemetry and the profile's heal statistics.

When every candidate fails, an optional `ai_healer(key, html, variables)` can
propose new candidates (Claude reading the page). The AI is a last resort and
is fenced in:

* only elements in `ai_keys` (profiles.AI_HEALABLE_ELEMENTS: fields that are
  filled or read and then verified) are ever healed by AI. Buttons such as
  preview_submit, next_page or final_submit never are, because a wrong click
  could save or commit marks;
* it is asked at most once per element per resolver (one resolver per run);
* for a per-record element (one whose candidates use {enrollment}) it is not
  asked when the profile already found that element for other records: the
  element is then missing for this record only, not broken;
* a suggestion is used only if it matches exactly one element and, for a
  per-record element, uses {enrollment} and sits inside that record's row
  (profiles.ROW_SCOPED_ELEMENTS). This is checked again for every new set of
  variables, so "the first input on the page" can never pass for every row.

Accepted suggestions are used for the rest of the run and reported with
source "ai".

Candidate forms: plain CSS (or `css=`), `xpath=`, `text=`, `label=`,
`placeholder=`. `{enrollment}` and `{portal_code}` are substituted first, with
the value escaped for the candidate's language so a quote in a value cannot
break (or inject into) the selector.
"""
import re
import time
from typing import Callable, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

from .errors import LocatorNotFound, PortalError
from .profiles import (AI_HEALABLE_ELEMENTS, ROW_SCOPED_ELEMENTS, TEMPLATE_VARS,
                       split_candidate)

__all__ = ["LocatorNotFound", "LocatorResolver", "render_candidate",
           "xpath_literal", "css_string_escape", "css_ident_escape"]

HealCallback = Callable[[str, str, int, str], None]
# ai_healer(element key, page HTML, template variables of the lookup) -> candidates
AIHealer = Callable[[str, str, Mapping[str, str]], List[str]]
_ENROLLMENT = "{enrollment}"

_PLACEHOLDER_RE = re.compile(r"\{(" + "|".join(TEMPLATE_VARS) + r")\}")
_CSS_LITERAL_RE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"")
_XPATH_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_SCRIPT_RE = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.S | re.I)
_AI_HTML_LIMIT = 60000
_POLL_SECONDS = 0.1


# ----------------------------------------------------------------- escaping
def xpath_literal(value: str) -> str:
    """An XPath 1.0 string literal for any value (concat() when it has both quotes)."""
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    parts = value.split("'")
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"


def css_string_escape(value: str) -> str:
    """Escape a value for use inside a quoted CSS string."""
    return (value.replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"')
            .replace("\n", "\\a "))


def css_ident_escape(value: str, leading: bool = False) -> str:
    """Escape a value for use inside a CSS identifier (#id, .class).

    `leading` is true when the value starts the identifier, where a digit must
    be written as a code point escape.
    """
    out = []
    for position, char in enumerate(value):
        if position == 0 and leading and char.isdigit():
            out.append(f"\\{ord(char):x} ")
        elif char.isalnum() or char in "_-" or ord(char) > 127:
            out.append(char)
        else:
            out.append("\\" + char)
    return "".join(out)


def _substitute(text: str, variables: Mapping[str, str], escape) -> str:
    return _PLACEHOLDER_RE.sub(
        lambda m: escape(str(variables.get(m.group(1), "")), text, m.start()), text)


def _render_css(body: str, variables: Mapping[str, str]) -> str:
    def outside(value: str, text: str, start: int) -> str:
        leading = start > 0 and text[start - 1] in "#."
        return css_ident_escape(value, leading=leading)

    pieces, last = [], 0
    for literal in _CSS_LITERAL_RE.finditer(body):
        pieces.append(_substitute(body[last:literal.start()], variables, outside))
        quote, inner = literal.group(0)[0], literal.group(0)[1:-1]
        pieces.append(quote + _substitute(
            inner, variables, lambda v, *_: css_string_escape(v)) + quote)
        last = literal.end()
    pieces.append(_substitute(body[last:], variables, outside))
    return "".join(pieces)


def _render_xpath(body: str, variables: Mapping[str, str]) -> str:
    pieces, last = [], 0
    for literal in _XPATH_LITERAL_RE.finditer(body):
        pieces.append(_substitute(body[last:literal.start()], variables,
                                  lambda v, *_: v))
        inner = literal.group(0)[1:-1]
        if _PLACEHOLDER_RE.search(inner):
            # Re-quote the whole literal so a quote in the value cannot end it.
            pieces.append(xpath_literal(_substitute(inner, variables, lambda v, *_: v)))
        else:
            pieces.append(literal.group(0))
        last = literal.end()
    pieces.append(_substitute(body[last:], variables, lambda v, *_: v))
    return "".join(pieces)


def render_candidate(candidate: str, variables: Optional[Mapping[str, str]] = None
                     ) -> Tuple[str, str]:
    """Return (kind, body) with template variables substituted and escaped."""
    variables = variables or {}
    kind, body = split_candidate(candidate)
    if kind == "css":
        return kind, _render_css(body, variables)
    if kind == "xpath":
        return kind, _render_xpath(body, variables)
    return kind, _substitute(body, variables, lambda v, *_: v).strip()


def _loose_text(text: str, allow_suffix: bool = False) -> "re.Pattern":
    """Case-insensitive, whitespace-collapsed equality as a regex."""
    words = [re.escape(w) for w in text.split()]
    suffix = r"\s*[:*]?" if allow_suffix else ""
    return re.compile(r"^\s*" + r"\s+".join(words) + suffix + r"\s*$", re.I)


# ----------------------------------------------------------------- resolver
class LocatorResolver:
    """Resolve profile elements on a Playwright page, healing with fallbacks.

    `elements` maps element keys to candidate lists (a normalized profile's
    "elements"). `wait_ms` is how long resolve() keeps polling for an element
    that is not there yet; exists() never waits.
    """

    def __init__(self, page, elements: Dict[str, Sequence[str]],
                 on_heal: Optional[HealCallback] = None,
                 ai_healer: Optional[AIHealer] = None, wait_ms: int = 0,
                 ai_keys: Optional[Collection[str]] = None,
                 row_scope: Optional[Mapping[str, str]] = None):
        self.page = page
        self.elements: Dict[str, List[str]] = {k: list(v) for k, v in elements.items()}
        self.on_heal = on_heal
        self.ai_healer = ai_healer
        self.wait_ms = max(0, int(wait_ms))
        self.ai_keys = frozenset(AI_HEALABLE_ELEMENTS if ai_keys is None else ai_keys)
        self.row_scope = dict(ROW_SCOPED_ELEMENTS if row_scope is None else row_scope)
        # Per-record elements: their profile candidates use {enrollment}.
        self._templated = {k for k, candidates in self.elements.items()
                           if any(_ENROLLMENT in c for c in candidates)} | set(self.row_scope)
        self._last: Dict[str, Tuple[str, int]] = {}
        self._ai_candidates: set = set()
        self._ai_asked: set = set()
        self._profile_hits: set = set()   # keys a profile candidate has resolved
        self._validated: set = set()      # AI candidates checked on this page load
        self._reported: set = set()
        page.on("framenavigated", self._on_navigated)

    # -- public API ----------------------------------------------------------
    def resolve(self, key: str, wait_ms: Optional[int] = None, **variables):
        """The first element matched by `key`'s candidates (a Playwright Locator).

        Raises LocatorNotFound, listing every candidate tried, when nothing
        matches within the wait and the AI healer (if any) has no answer.
        """
        return self._resolve(key, variables, self.wait_ms if wait_ms is None else wait_ms,
                             allow_ai=True)

    def exists(self, key: str, **variables) -> bool:
        """Whether `key` matches right now. Never raises and never asks the AI."""
        try:
            self._resolve(key, variables, 0, allow_ai=False)
            return True
        except Exception:  # noqa: BLE001 - a probe must not break the caller
            return False

    def last_match(self, key: str) -> Optional[Tuple[str, int]]:
        """(candidate, index) that last resolved `key`, or None."""
        return self._last.get(key)

    def candidates(self, key: str) -> List[str]:
        return list(self.elements.get(key, []))

    def count(self, key: str, **variables) -> int:
        """How many elements the first matching profile candidate of `key` matches.

        For list-like elements (e.g. confirm_rows). 0 when nothing matches.
        Never asks the AI and never uses AI-suggested candidates.
        """
        for index, candidate in enumerate(self.elements.get(key, [])):
            if (key, candidate) in self._ai_candidates:
                continue
            found = self._candidate(candidate, variables, [])
            if found is not None:
                self._profile_hits.add(key)
                self._record(key, candidate, index, "profile")
                return found[1]
        return 0

    # -- internals -------------------------------------------------------------
    def _on_navigated(self, frame) -> None:
        if frame == self.page.main_frame:
            self._reported.clear()
            self._validated.clear()

    def _resolve(self, key: str, variables: Mapping[str, str], wait_ms: int,
                 allow_ai: bool):
        deadline = time.monotonic() + wait_ms / 1000.0
        notes: List[str] = []
        while True:
            for index, candidate in enumerate(self.elements.get(key, [])):
                from_ai = (key, candidate) in self._ai_candidates
                locator = self._match(candidate, variables, notes)
                if locator is None:
                    continue
                if from_ai and not self._ai_candidate_ok(key, candidate, variables, notes):
                    continue
                if not from_ai:
                    self._profile_hits.add(key)
                self._record(key, candidate, index, "ai" if from_ai else "profile")
                return locator
            if time.monotonic() >= deadline:
                break
            time.sleep(_POLL_SECONDS)

        if allow_ai and self.ai_healer is not None:
            if key not in self.ai_keys:
                pass  # never healed by AI (buttons, confirmation check, ...)
            elif key in self._ai_asked:
                notes.append("the AI healer was already asked about this element in this run")
            elif key in self._templated and key in self._profile_hits:
                notes.append("the profile finds this element for other records, so it is "
                             "missing for this record only; the AI healer was not asked")
            else:
                locator = self._ask_ai(key, variables, notes)
                if locator is not None:
                    return locator
        tried = [self._describe(c, variables) for c in self.elements.get(key, [])
                 if (key, c) not in self._ai_candidates]
        raise LocatorNotFound(key, tried, list(dict.fromkeys(notes)))

    def _ask_ai(self, key: str, variables: Mapping[str, str], notes: List[str]):
        self._ai_asked.add(key)
        try:
            html = _SCRIPT_RE.sub("", self.page.content())[:_AI_HTML_LIMIT]
            suggestions = self.ai_healer(key, html, dict(variables)) or []
        except Exception as exc:  # noqa: BLE001 - AI must never break a run
            notes.append(f"AI healer unavailable: {exc}")
            return None
        known = self.elements.setdefault(key, [])
        for candidate in suggestions:
            if not isinstance(candidate, str) or not candidate.strip() or candidate in known:
                continue
            locator = self._match(candidate, variables, notes)
            if locator is None or not self._ai_candidate_ok(key, candidate, variables, notes):
                continue
            known.append(candidate)
            self._ai_candidates.add((key, candidate))
            self._record(key, candidate, len(known) - 1, "ai")
            return locator
        return None

    def _ai_candidate_ok(self, key: str, candidate: str, variables: Mapping[str, str],
                         notes: List[str]) -> bool:
        """Whether an AI suggestion may be used for these variables (cached per page)."""
        memo = (key, candidate, tuple(sorted((k, str(v)) for k, v in variables.items())))
        if memo in self._validated:
            return True
        problem = self._ai_problem(key, candidate, variables)
        if problem:
            notes.append(f"AI suggestion {candidate!r} rejected: {problem}")
            return False
        self._validated.add(memo)
        return True

    def _ai_problem(self, key: str, candidate: str, variables: Mapping[str, str]
                    ) -> Optional[str]:
        if key in self._templated and _ENROLLMENT not in candidate:
            return ("it does not use {enrollment}, so it would find the same element "
                    "for every record")
        found = self._candidate(candidate, variables, [])
        if found is None:
            return "it matches nothing"
        locator, count = found
        if count != 1:
            return f"it matches {count} elements instead of exactly one"
        container_key = self.row_scope.get(key)
        if not container_key:
            return None
        try:
            row = self._resolve(container_key, variables, 0, allow_ai=False)
        except Exception:  # noqa: BLE001
            return f"the {container_key} of this record was not found to check it against"
        handle = None
        try:
            handle = locator.first.element_handle()
            inside = bool(row.evaluate("(row, el) => row.contains(el)", handle))
        except Exception as exc:  # noqa: BLE001
            return f"it could not be checked against the {container_key}: {exc}"
        finally:
            if handle is not None:
                try:
                    handle.dispose()
                except Exception:  # noqa: BLE001
                    pass
        return None if inside else f"the element it finds is outside this record's {container_key}"

    def _candidate(self, candidate: str, variables: Mapping[str, str], notes: List[str]):
        """(locator matching every element, count) or None when nothing matches."""
        try:
            kind, body = render_candidate(candidate, variables)
            locator = self._locator(kind, body)
            count = locator.count()
            return (locator, count) if count > 0 else None
        except Exception as exc:  # noqa: BLE001 - invalid selector on this page
            message = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            notes.append(f"{candidate}: {message[:160]}")
            return None

    def _match(self, candidate: str, variables: Mapping[str, str], notes: List[str]):
        found = self._candidate(candidate, variables, notes)
        return found[0].first if found is not None else None

    def _locator(self, kind: str, body: str):
        page = self.page
        if kind == "css":
            return page.locator(body)
        if kind == "xpath":
            return page.locator("xpath=" + body)
        if kind == "text":
            pattern = _loose_text(body)
            value = css_string_escape(body)
            return (page.get_by_role("button", name=pattern)
                    .or_(page.get_by_role("link", name=pattern))
                    .or_(page.locator(f"input[type='submit'][value='{value}' i], "
                                      f"input[type='button'][value='{value}' i]")))
        if kind == "label":
            return page.get_by_label(_loose_text(body, allow_suffix=True))
        if kind == "placeholder":
            return page.get_by_placeholder(_loose_text(body))
        raise PortalError(f"Unsupported locator kind '{kind}'.")

    def _record(self, key: str, candidate: str, index: int, source: str) -> None:
        self._last[key] = (candidate, index)
        if (index > 0 or source == "ai") and key not in self._reported:
            self._reported.add(key)
            if self.on_heal is not None:
                self.on_heal(key, candidate, index, source)

    @staticmethod
    def _describe(candidate: str, variables: Mapping[str, str]) -> str:
        try:
            kind, body = render_candidate(candidate, variables)
        except Exception:  # noqa: BLE001
            return candidate
        return body if kind == "css" else f"{kind}={body}"
