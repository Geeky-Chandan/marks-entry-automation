"""Playwright page object for an examination portal described by a profile.

PortalDriver knows *how* to perform each portal step (sign in, open a sheet,
type a mark, save a page, preview, submit, read the records back) using the
profile's locator candidates through LocatorResolver. It does not decide what
to do when a step fails; it classifies the failure instead:

* TransientPortalError - HTTP >= 500, the portal's error page, or a navigation
  timeout. Worth retrying.
* SessionLostError     - the session marker disappeared (expired session).
  Sign in again with login(), then return with reopen_current_page()
  (relogin() does both).
* PortalValidationError - the portal re-rendered the page with its validation
  message instead of accepting the values (Save & Next or Save & Preview).
* PortalError          - anything else the portal did unexpectedly.

The run worker (runner.py) combines these with RetryPolicy/CircuitBreaker.
Instantiate and use a driver inside one thread: Playwright's sync API is not
thread-safe.

A Save & Next can fail after the portal accepted the page: the post is
answered with a redirect to the next page (POST/redirect/GET) and only that
page load fails (503, timeout, expired session). The driver remembers such a
save, and complete_interrupted_save() loads the page the portal redirected
to instead of posting the page a second time.

Tracing never records credentials: the Playwright trace starts only after
the first successful sign-in, and every later sign-in (relogin after an
expired session) happens while recording is paused. The trace is kept as
chunks that stop() merges into one trace.zip the trace viewer opens.
"""
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from . import profiles
from .errors import PortalError, PortalValidationError, SessionLostError, TransientPortalError
from .locators import (AIHealer, HealCallback, LocatorNotFound, LocatorResolver,
                       css_string_escape)

__all__ = ["PortalDriver", "PortalError", "PortalValidationError", "SessionLostError",
           "TransientPortalError", "TRACE_MARKER"]

# How long resolve() keeps polling for an element a page renders late.
ELEMENT_WAIT_MS = 1500
_PAGE_INDICATOR_RE = re.compile(r"(\d+)\s*(?:of|/)\s*(\d+)", re.I)
# Entry written into every trace.zip this driver produces. Traces without it
# predate credential-free tracing and may hold the portal password.
TRACE_MARKER = "marks-entry-trace.json"
_TRACE_ENTRIES = ("trace.trace", "trace.network", "trace.stacks")


@dataclass
class AcceptedSave:
    """A Save & Next the portal accepted whose next page did not load."""
    url: str                # where the portal redirected the posted page
    page: int               # the page that was saved
    total: Optional[int]    # page count shown before the save, if any
    fingerprint: str        # entry table text before the save (no page indicator)


class PortalDriver:
    """Synchronous profile-driven driver. Instantiate inside a worker thread."""

    def __init__(self, base_url: str, headless: bool = True, slow_mo: int = 0,
                 selector_overrides: Optional[dict] = None, spec: Optional[dict] = None,
                 action_timeout_ms: int = 15000, type_delay_ms: int = 0,
                 trace_path: Optional[Path] = None, video_dir: Optional[Path] = None,
                 on_heal: Optional[HealCallback] = None,
                 ai_healer: Optional[AIHealer] = None):
        normalized = profiles.normalize_spec(spec if spec is not None else profiles.BUILTIN_SPEC)
        self.spec = profiles.apply_legacy_overrides(normalized, selector_overrides or {})
        self.paths: Dict[str, str] = self.spec["paths"]
        self.flow: Dict = self.spec["flow"]
        self.base_url = (base_url or self.spec.get("origin") or "").rstrip("/")
        self.headless = headless
        self.slow_mo = slow_mo
        self.action_timeout_ms = int(action_timeout_ms)
        self.type_delay_ms = max(0, int(type_delay_ms))
        self.trace_path = Path(trace_path) if trace_path else None
        self.video_dir = Path(video_dir) if video_dir else None
        self.on_heal = on_heal
        self.ai_healer = ai_healer

        # Set by stop() when the artifact was written.
        self.trace_saved: Optional[Path] = None
        self.video_saved: Optional[Path] = None

        self._playwright = None
        self._browser = None
        self._context = None
        self._video = None
        # Tracing state: started once (after the first sign-in), recording a
        # chunk or paused, the chunk files saved so far, and whether the
        # trace must be discarded because a pause failed.
        self._trace_started = False
        self._trace_recording = False
        self._trace_parts: List[Path] = []
        self._trace_tainted = False
        self.page = None
        self.locators: Optional[LocatorResolver] = None
        self._last_status: Optional[int] = None
        self._portal_code: Optional[str] = None
        self._page_number = 1
        self._entry_row_seen = False
        # First URL a posted form was redirected to (see _on_request), and a
        # Save & Next that the portal accepted but whose next page failed.
        self._post_redirect: Optional[str] = None
        self._accepted_save: Optional[AcceptedSave] = None

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> "PortalDriver":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise PortalError(
                "Playwright is not installed. Run 'pip install playwright' and "
                "'playwright install chromium' in the backend environment."
            ) from exc

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                headless=self.headless, slow_mo=self.slow_mo,
            )
        except Exception as exc:
            self._playwright.stop()
            self._playwright = None
            raise PortalError(
                "Chromium could not be launched. Run 'playwright install chromium' "
                f"in the backend environment. Underlying error: {exc}"
            ) from exc

        options = {"viewport": {"width": 1366, "height": 900}}
        if self.video_dir:
            self.video_dir.mkdir(parents=True, exist_ok=True)
            options["record_video_dir"] = str(self.video_dir)
            options["record_video_size"] = {"width": 1366, "height": 900}
        self._context = self._browser.new_context(**options)
        self._context.set_default_timeout(self.action_timeout_ms)
        self._context.set_default_navigation_timeout(self.action_timeout_ms)
        # Tracing starts after the first successful login() (see _resume_trace).

        self.page = self._context.new_page()
        self._video = self.page.video if self.video_dir else None
        self.page.on("response", self._on_response)
        self.page.on("request", self._on_request)
        self.locators = LocatorResolver(self.page, self.spec["elements"],
                                        on_heal=self.on_heal, ai_healer=self.ai_healer,
                                        wait_ms=ELEMENT_WAIT_MS)
        return self

    def stop(self) -> None:
        """Close the browser and save the trace/video. Never raises."""
        if self._context is not None:
            self._pause_trace()
        self._save_trace()  # merges the parts, or deletes them if the trace is tainted
        for closer in (self._context, self._browser):
            try:
                if closer:
                    closer.close()
            except Exception:  # noqa: BLE001
                pass
        if self._video is not None:
            self._save_video()
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:  # noqa: BLE001
            pass
        self._playwright = self._browser = self._context = self.page = None
        self._video = None
        self.locators = None

    # -- tracing ---------------------------------------------------------------
    def _part_path(self) -> Path:
        return self.trace_path.with_name(
            f"{self.trace_path.stem}.part{len(self._trace_parts) + 1}{self.trace_path.suffix}")

    def _pause_trace(self) -> None:
        """End the current trace session and save it as a part (before typing
        credentials). A full stop, not stop_chunk(): Playwright keeps logging
        network traffic between chunks and copies the whole log into every
        chunk, so the posted login form would land in the next chunk."""
        if not self._trace_started:
            return
        self._trace_started = self._trace_recording = False
        try:
            part = self._part_path()
            part.parent.mkdir(parents=True, exist_ok=True)
            self._context.tracing.stop(path=str(part))
            if part.is_file():
                self._trace_parts.append(part)
        except Exception:  # noqa: BLE001
            # Recording may still be on: the password must not end up in a
            # trace, so stop tracing for good and keep no trace at all.
            self._trace_tainted = True
            try:
                self._context.tracing.stop()
            except Exception:  # noqa: BLE001
                pass

    def _resume_trace(self) -> None:
        """Start a new trace session once the portal session is established."""
        if not self.trace_path or self._trace_tainted or self._trace_started \
                or self._context is None:
            return
        try:
            self._context.tracing.start(screenshots=True, snapshots=True, sources=False)
            self._trace_started = self._trace_recording = True
        except Exception:  # noqa: BLE001 - a run never fails because tracing did
            pass

    def _save_trace(self) -> None:
        """Merge the saved chunks into trace_path (or discard them when tainted)."""
        parts = [p for p in self._trace_parts if p.is_file()]
        self._trace_parts = []
        try:
            if self._trace_tainted or not parts:
                return
            target = self.trace_path
            target.unlink(missing_ok=True)
            marker = json.dumps({"producer": "marks-entry engine", "chunks": len(parts),
                                 "credentials": "never recorded"})
            if len(parts) == 1:
                shutil.move(str(parts[0]), str(target))
                with zipfile.ZipFile(target, "a") as archive:
                    archive.writestr(TRACE_MARKER, marker)
            else:
                # The trace viewer loads every '<name>.trace' entry of the
                # archive (with its '<name>.network' and '<name>.stacks') and
                # shares 'resources/', so chunks merge by prefixing their
                # entries with the chunk number.
                seen = set()
                with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as merged:
                    for number, part in enumerate(parts):
                        with zipfile.ZipFile(part) as chunk:
                            for name in chunk.namelist():
                                out = name if number == 0 or name not in _TRACE_ENTRIES \
                                    else f"{number}-{name}"
                                if out in seen:
                                    continue
                                seen.add(out)
                                merged.writestr(out, chunk.read(name))
                    merged.writestr(TRACE_MARKER, marker)
            if target.is_file():
                self.trace_saved = target
        except Exception:  # noqa: BLE001 - shutdown must not mask the run result
            pass
        finally:
            for part in parts:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass

    def _save_video(self) -> None:
        try:
            raw = Path(self._video.path())
            target = self.video_dir / "video.webm"
            if raw.is_file() and raw != target:
                shutil.move(str(raw), str(target))
            if target.is_file():
                self.video_saved = target
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "PortalDriver":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.stop()
        return False

    # -- helpers -------------------------------------------------------------
    def screenshot(self, path: Path, full_page: bool = True) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=full_page)
        return path.name

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _path(self, name: str, **variables) -> str:
        template = self.paths.get(name)
        if not template:
            raise PortalError(f"The portal profile has no '{name}' path.")
        for key, value in variables.items():
            template = template.replace("{" + key + "}", quote(str(value), safe=""))
        return template

    def _on_response(self, response) -> None:
        try:
            if response.request.is_navigation_request() and \
                    response.frame == self.page.main_frame:
                self._last_status = response.status
        except Exception:  # noqa: BLE001 - page may be closing
            pass

    def _on_request(self, request) -> None:
        """Remember where the portal sent a posted form (the first redirect).

        Requests are reported for every hop of a redirect chain, before any
        of them is answered, so this is known even when loading the target
        later fails or times out.
        """
        try:
            previous = request.redirected_from
            if previous is not None and previous.method == "POST" \
                    and request.is_navigation_request() \
                    and request.frame == self.page.main_frame:
                self._post_redirect = request.url
        except Exception:  # noqa: BLE001 - page may be closing
            pass

    def _timeout_error(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        return PlaywrightTimeoutError

    def _goto(self, path: str) -> None:
        self._load(self._url(path), path)

    def _load(self, url: str, label: str) -> None:
        self._last_status = None
        try:
            self.page.goto(url, wait_until="domcontentloaded")
        except self._timeout_error() as exc:
            raise TransientPortalError(f"The portal did not answer within "
                                       f"{self.action_timeout_ms} ms ({label}).") from exc
        except Exception as exc:  # noqa: BLE001 - net::ERR_* while the portal restarts
            raise TransientPortalError(f"Could not load {label}: {exc}") from exc

    def _click_and_wait(self, key: str, **variables) -> None:
        """Click an element that submits a form or follows a link, then wait."""
        target = self.locators.resolve(key, **variables)
        self._last_status = None
        try:
            with self.page.expect_navigation(wait_until="domcontentloaded",
                                             timeout=self.action_timeout_ms):
                target.click()
        except self._timeout_error() as exc:
            raise TransientPortalError(
                f"The portal did not respond to '{key}' within "
                f"{self.action_timeout_ms} ms.") from exc

    def _text(self, key: str, **variables) -> str:
        try:
            return self.locators.resolve(key, wait_ms=0, **variables).inner_text().strip()
        except Exception:  # noqa: BLE001
            return ""

    def _expect_signed_in_page(self, what: str) -> None:
        self.check_transient()
        if self.is_session_lost():
            raise SessionLostError(f"The portal session expired while opening {what}.")

    # -- state probes --------------------------------------------------------
    @property
    def portal_code(self) -> Optional[str]:
        """Sheet code of the entry page last opened, or None."""
        return self._portal_code

    @property
    def page_number(self) -> int:
        """1-based page of the sheet the driver is on."""
        return self._page_number

    def check_transient(self) -> None:
        """Raise TransientPortalError if the last page is a server error page."""
        status = self._last_status
        if (status is not None and status >= 500) or self.locators.exists("error_page"):
            label = f"HTTP {status}" if status and status >= 500 else "error page"
            detail = self._text("error_page")
            raise TransientPortalError(
                f"The portal answered with a temporary error ({label})"
                + (f": {detail[:200]}" if detail else "."))

    def is_session_lost(self) -> bool:
        """True when the page lacks the session marker (signed out or expired)."""
        return not self.locators.exists("session_marker")

    def page_info(self) -> Tuple[int, Optional[int]]:
        """(current page, total pages or None) from the page indicator."""
        text = self._text("page_indicator") if self.locators.exists("page_indicator") else ""
        match = _PAGE_INDICATOR_RE.search(text)
        if match:
            return int(match.group(1)), int(match.group(2))
        return self._page_number, None

    def current_page_number(self) -> int:
        return self.page_info()[0]

    def has_next_page(self) -> bool:
        if str(self.flow.get("pagination", "auto")) == "none":
            return False
        return self.locators.exists("next_page")

    # -- portal actions ------------------------------------------------------
    def open_login_page(self) -> None:
        self._goto(self._path("login"))
        self.check_transient()

    def login(self, username: str, password: str) -> None:
        """Sign in. The trace is paused from here until the session exists, so
        neither the typed password nor the posted form is ever recorded."""
        self._pause_trace()
        self.open_login_page()
        self.locators.resolve("username_input").fill(username)
        self.locators.resolve("password_input").fill(password)
        self._click_and_wait("login_submit")
        self.check_transient()
        if self.locators.exists("login_error"):
            message = self._text("login_error")
            raise PortalError(f"Portal rejected the sign in: {message}")
        if self.is_session_lost():
            raise PortalError("Portal did not establish a session after sign in.")
        self._resume_trace()

    def relogin(self, username: str, password: str) -> None:
        """Sign in again and return to the entry page that was open, if any.

        The run worker calls login() and reopen_current_page() as separate
        steps instead, so a sign-in is counted even when the reload after it
        fails.
        """
        self.login(username, password)
        self.reopen_current_page()

    def reopen_current_page(self) -> None:
        """Load the current entry page again (after a transient error)."""
        if self._portal_code is not None:
            self.open_entry_page(self._portal_code, self._page_number)

    def open_entry_page(self, portal_code: str, page: int = 1) -> None:
        path = self._path("entry", portal_code=portal_code)
        if page > 1:
            param = self.flow.get("page_param") or "page"
            path += ("&" if "?" in path else "?") + f"{param}={int(page)}"
        self._goto(path)
        self._expect_signed_in_page(f"the marks sheet for {portal_code}")
        if not self.locators.exists("entry_table"):
            raise PortalError(
                f"Marks entry table for '{portal_code}' was not found on the portal."
            )
        self._portal_code = portal_code
        self._page_number = page
        self._accepted_save = None   # the sheet is open again: nothing left to finish

    def _raise_if_rejected(self, what: str) -> None:
        """Raise when the portal re-rendered the page instead of accepting it."""
        if self.locators.exists("validation_error"):
            raise PortalValidationError(self._text("validation_error"))
        status = self._last_status
        if status is not None and 400 <= status < 500:
            raise PortalError(f"The portal refused {what} (HTTP {status}).")

    def _entry_fingerprint(self) -> str:
        try:
            return self.locators.resolve("entry_table", wait_ms=0).inner_text()
        except Exception:  # noqa: BLE001
            return ""

    def save_and_next(self) -> None:
        """Save the current page (portal drafts) and move to the next one.

        Raises PortalValidationError when the portal rejects the page's values
        and PortalError when the click did not lead to the next page, so a
        rejected save is never mistaken for a saved one. When the portal
        accepted the page but loading the next one failed, the transient or
        session error is raised and the save is remembered for
        complete_interrupted_save().
        """
        before, total_before = self.page_info()
        fingerprint = self._entry_fingerprint() if total_before is None else ""
        self._accepted_save = None
        self._post_redirect = None
        try:
            self._click_and_wait("next_page")
            self._expect_signed_in_page("the next page of the sheet")
        except (TransientPortalError, SessionLostError):
            target = self._post_redirect
            if target and self._is_entry_url(target):
                self._accepted_save = AcceptedSave(target, before, total_before, fingerprint)
            raise
        self._raise_if_rejected("the page save")
        if not self.locators.exists("entry_table"):
            raise PortalError("The next page of the marks sheet did not load.")
        problem = self._move_on(before, total_before, fingerprint)
        if problem:
            raise PortalError(problem)

    def _move_on(self, before: int, total_before: Optional[int], fingerprint: str
                 ) -> Optional[str]:
        """Take the page now shown as the one after `before`, or say why it is not."""
        reported, total = self.page_info()
        if total is not None:
            # Trust the indicator when the portal shows one.
            if total_before is not None and reported != before + 1:
                return (f"Save & Next did not move on: the portal shows page {reported} of "
                        f"{total} after saving page {before}.")
            self._page_number = reported
            return None
        if fingerprint and self._entry_fingerprint() == fingerprint:
            return "Save & Next did not move on: the portal shows the same page of the sheet again."
        self._page_number += 1
        return None

    def _is_entry_url(self, url: str) -> bool:
        """Whether a URL is an entry page of the sheet that is open (any page)."""
        if self._portal_code is None:
            return False
        expected = urlsplit(urljoin(self.base_url + "/",
                                    self._path("entry", portal_code=self._portal_code)))
        actual = urlsplit(url)
        if (actual.scheme, actual.netloc, actual.path.rstrip("/")) != \
                (expected.scheme, expected.netloc, expected.path.rstrip("/")):
            return False
        query = dict(parse_qsl(actual.query, keep_blank_values=True))
        return all(query.get(key) == value
                   for key, value in parse_qsl(expected.query, keep_blank_values=True))

    @property
    def has_accepted_save(self) -> bool:
        """A Save & Next was accepted but its next page has not been loaded yet."""
        return self._accepted_save is not None

    def complete_interrupted_save(self) -> bool:
        """Finish a Save & Next the portal accepted although its next page failed.

        The portal accepted the page when it answered the post with a redirect
        to an entry page of the sheet; only loading that page failed. Loading
        the page it redirected to then completes the step without posting the
        page again. Returns True when that page is the next page of the sheet
        (the driver is now on it), and False when no such save is pending or
        the page shown is not the next one: the caller then reopens the sheet
        and saves again. Raises TransientPortalError or SessionLostError like
        any page load; the save then stays pending for the next try.
        """
        pending = self._accepted_save
        if pending is None:
            return False
        self._load(pending.url, "the next page of the sheet")
        self._expect_signed_in_page("the next page of the sheet")
        self._accepted_save = None
        if not self.locators.exists("entry_table") or self.locators.exists("validation_error"):
            return False
        return self._move_on(pending.page, pending.total, pending.fingerprint) is None

    def has_row(self, enrollment: str) -> bool:
        """Whether this page lists the enrollment.

        Until entry_row has matched once in this session, the marks field
        itself also counts, so drifted entry_row candidates do not make every
        record look absent.
        """
        if self.locators.exists("entry_row", enrollment=enrollment):
            self._entry_row_seen = True
            return True
        if not self._entry_row_seen:
            return self.locators.exists("marks_input", enrollment=enrollment)
        return False

    def _marks_field(self, enrollment: str):
        try:
            return self.locators.resolve("marks_input", enrollment=enrollment)
        except LocatorNotFound as exc:
            raise PortalError(
                f"The portal has no input for enrollment {enrollment}. {exc}") from exc

    def fill_marks(self, enrollment: str, value: str) -> None:
        """Type a value into the enrollment's marks field (like a person when
        type_delay_ms > 0) and leave the field so portal scripts see a change."""
        field = self._marks_field(enrollment)
        field.scroll_into_view_if_needed()
        field.fill("")
        if self.type_delay_ms:
            field.press_sequentially(value, delay=self.type_delay_ms)
        else:
            field.fill(value)
        field.blur()

    def read_marks(self, enrollment: str) -> str:
        return self._marks_field(enrollment).input_value()

    def submit_for_preview(self) -> None:
        self._accepted_save = None
        self._click_and_wait("preview_submit")
        self._expect_signed_in_page("the confirmation page")
        self._raise_if_rejected("the confirmation request")
        if not self.locators.exists("confirm_table"):
            raise PortalError("Portal did not render the confirmation page.")

    def read_confirmed(self, enrollment: str) -> Optional[str]:
        """Marks the confirmation page lists for an enrollment, or None if it is
        not listed. Never asks the AI healer."""
        if not self.locators.exists("confirm_row", enrollment=enrollment):
            return None
        try:
            return self.locators.resolve("confirm_marks", wait_ms=0,
                                         enrollment=enrollment).inner_text().strip()
        except LocatorNotFound:
            return ""

    def confirmation_count(self) -> int:
        """How many entry rows the confirmation table lists."""
        return self.locators.count("confirm_rows")

    def forget_sheet(self) -> None:
        """Stop treating the entry sheet as the page to return to on recovery."""
        self._portal_code = None
        self._accepted_save = None

    def final_submit(self) -> str:
        """Commit the sheet. Returns the portal's reference number ('' if none).

        Never retried by the engine: a repeated final submit is not known to be
        idempotent on every portal. After the click the entry sheet is no
        longer a page to recover to (many portals lock it once submitted), so
        a later recovery only signs in again.
        """
        self._portal_code = None
        self._accepted_save = None
        self._click_and_wait("final_submit")
        self.check_transient()
        if not self.locators.exists("success_banner"):
            raise PortalError("Portal did not confirm the submission.")
        return self._text("reference_number") if self.locators.exists("reference_number") \
            else ""

    def open_records(self, portal_code: str) -> None:
        """Open the read-only recorded-marks page used for reconciliation."""
        self._goto(self._path("records", portal_code=portal_code))
        self._expect_signed_in_page(f"the recorded marks of {portal_code}")

    def read_recorded(self, enrollment: str) -> Optional[str]:
        """Recorded marks of one enrollment, or None when it is not on record."""
        if not self.locators.exists("records_row", enrollment=enrollment):
            return None
        try:
            cell = self.locators.resolve("records_marks", wait_ms=0, enrollment=enrollment)
        except LocatorNotFound:
            return None
        return cell.inner_text().strip()

    def read_records_aside(self, portal_code: str,
                           enrollments: Sequence[str]) -> Dict[str, Optional[str]]:
        """Recorded marks of some enrollments (None: not on record), read in a
        second tab so the page open in the main tab (the confirmation page)
        stays as it is. Empty when the profile has no records page. Never
        asks the AI healer."""
        if not enrollments or self._context is None or not self.paths.get("records") \
                or not self.spec["elements"].get("records_row"):
            return {}
        url = self._url(self._path("records", portal_code=portal_code))
        page = self._context.new_page()
        try:
            page.set_default_timeout(self.action_timeout_ms)
            response = page.goto(url, wait_until="domcontentloaded")
            if response is not None and response.status >= 400:
                raise PortalError(f"The portal's records page answered HTTP {response.status}.")
            reader = LocatorResolver(page, self.spec["elements"])
            values: Dict[str, Optional[str]] = {}
            for enrollment in enrollments:
                values[enrollment] = None
                if not reader.exists("records_row", enrollment=enrollment):
                    continue
                try:
                    values[enrollment] = reader.resolve(
                        "records_marks", wait_ms=0, enrollment=enrollment).inner_text().strip()
                except LocatorNotFound:
                    pass
            return values
        finally:
            video = page.video
            try:
                page.close()
                if video is not None:
                    video.delete()   # the run keeps one video: the main tab's
            except Exception:  # noqa: BLE001 - cleanup of a helper tab
                pass

    def list_sheet_codes(self) -> List[str]:
        """Codes of the mark sheets linked from the portal's course list."""
        self._goto(self._path("courses"))
        self._expect_signed_in_page("the course list")
        prefix = self.paths["entry"].split("{portal_code}")[0]
        links = self.page.locator(f"a[href*='{css_string_escape(prefix)}']")
        codes: List[str] = []
        for i in range(links.count()):
            href = links.nth(i).get_attribute("href") or ""
            code = href.rstrip("/").split(prefix)[-1].split("?")[0].split("/")[0]
            if code and code not in codes:
                codes.append(code)
        return codes
