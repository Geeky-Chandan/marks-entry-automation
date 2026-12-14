"""Exception hierarchy of the automation engine.

Everything the engine raises on purpose derives from PortalError, so callers
(the run worker, the API routes) can tell "the portal did not behave" apart
from programming errors. The subclasses tell the run worker how to recover:

* TransientPortalError  - retry with backoff (HTTP 5xx, error page, timeout)
* SessionLostError      - sign in again and return to the same page
* PortalValidationError - the portal refused entered values; its message is kept
                          so the engine can tell which records it named
* LocatorNotFound       - no candidate of a profile element matched
"""
from typing import Sequence


class PortalError(RuntimeError):
    """The portal did not behave as the driver expected."""


class TransientPortalError(PortalError):
    """A failure that is expected to go away on retry (503, error page, timeout)."""


class SessionLostError(PortalError):
    """The portal session expired; the page no longer shows the session marker."""


class PortalValidationError(PortalError):
    """The portal rejected the values posted with a page (its validation message)."""

    def __init__(self, message: str):
        self.message = (message or "").strip()
        super().__init__("Portal validation failed: "
                         + (self.message or "the portal gave no reason."))


class LocatorNotFound(PortalError):
    """No candidate of a profile element matched anything on the page."""

    def __init__(self, key: str, tried: Sequence[str], notes: Sequence[str] = ()):
        self.key = key
        self.tried = list(tried)
        detail = "; ".join(self.tried) if self.tried else "no candidates configured"
        extra = f" ({'; '.join(notes)})" if notes else ""
        super().__init__(
            f"Element '{key}' was not found on the portal page. Tried: {detail}{extra}"
        )
