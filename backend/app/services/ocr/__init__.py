"""Offline OCR engine for photographed / scanned mark sheets.

Free, local, no API key: RapidOCR (PP-OCR models on onnxruntime) reads the
text, and the modules here turn a photo of a hand-written or printed mark list
into rows for the app's existing validation, roster matching and human
approval::

    from app.services.ocr import read_sheet, SheetReadError

    result = read_sheet([("sheet.jpg", data)], max_marks=40, roster=roster)
    for row in result["rows"]:
        row["enrollment"], row["name"], row["marks"], row["legibility"], row["note"]

Safety rule: a value is never guessed. Anything the engine is not sure of is
marked ``uncertain`` or ``illegible`` (with the raw reading in ``note``) so a
person reviews it; an illegible mark is left empty.

Modules: ``loading`` (files -> pages), ``normalise`` (flatten, rotate,
deskew), ``recognizer`` (RapidOCR wrapper), ``layout`` (header, columns,
rows), ``fields`` (cell cleaning rules), ``api`` (``read_sheet``).
"""
from .api import DEFAULT_OPTIONS, read_sheet
from .errors import SheetReadError
from .recognizer import warm_up

__all__ = ["read_sheet", "SheetReadError", "DEFAULT_OPTIONS", "warm_up"]
