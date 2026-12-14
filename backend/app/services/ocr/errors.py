"""The one exception the OCR engine raises for input it cannot use.

It subclasses ValueError so existing callers that already turn ValueError into
an HTTP 400 (the scan router does) keep working unchanged when the engine
replaces the model-based scan. The message is written for a teacher, not a
developer: it says what is wrong and what to do about it.
"""


class SheetReadError(ValueError):
    """Unusable upload: wrong type, empty, too large, too many pages, or no
    mark table could be found. ``str(error)`` is safe to show to the user."""
