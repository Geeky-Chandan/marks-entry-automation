"""The OCR model: one RapidOCR instance per process, used under a lock.

RapidOCR (PP-OCR detection + recognition models run by onnxruntime) works
offline, needs no key and reads both print and neat handwriting well. Three
facts shape this wrapper:

* Creating the instance loads ~3 ONNX models (about a second), so it is made
  lazily on first use and then shared.
* ``RapidOCR.__call__`` stores its per-call options (use_det, use_rec, ...)
  on the instance, so two threads calling it at once would trample each
  other's settings. FastAPI runs sync endpoints in a thread pool, therefore
  every call goes through one lock. onnxruntime already uses all CPU cores
  inside a call, so serialising calls costs little throughput.
* It logs every call at INFO level; the engine silences that.

Results come back as ``TextBox`` objects: the text, the model's confidence
(0-1) and the 4-point quad in the coordinates of the image passed in.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

_engine = None
_engine_lock = threading.Lock()   # guards creation and every call


@dataclass(eq=False)
class TextBox:
    """One piece of text found on a page."""
    text: str
    score: float
    quad: np.ndarray                       # (4, 2) float32: tl, tr, br, bl
    meta: dict = field(default_factory=dict)

    @property
    def x0(self) -> float:
        return float(self.quad[:, 0].min())

    @property
    def x1(self) -> float:
        return float(self.quad[:, 0].max())

    @property
    def y0(self) -> float:
        return float(self.quad[:, 1].min())

    @property
    def y1(self) -> float:
        return float(self.quad[:, 1].max())

    @property
    def cx(self) -> float:
        return float(self.quad[:, 0].mean())

    @property
    def cy(self) -> float:
        return float(self.quad[:, 1].mean())

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    def rect(self) -> List[float]:
        return [round(self.x0, 1), round(self.y0, 1), round(self.x1, 1), round(self.y1, 1)]

    def __repr__(self) -> str:  # compact, for debugging layouts
        return f"TextBox({self.text!r}, {self.score:.2f}, x={self.x0:.0f}-{self.x1:.0f}, y={self.cy:.0f})"


def _quiet_logging() -> None:
    for name in ("RapidOCR", "rapidocr"):
        log = logging.getLogger(name)
        log.setLevel(logging.ERROR)
        for handler in log.handlers:
            handler.setLevel(logging.ERROR)


def get_engine():
    """The shared RapidOCR instance (created on first use)."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                from rapidocr import RapidOCR  # heavy import: only when OCR is used
                _quiet_logging()
                _engine = RapidOCR(params={
                    "Global.log_level": "error",
                    # Keep low-confidence reads: an unclear mark must reach the
                    # layout step so it can be *flagged*, not silently dropped
                    # (a dropped scrawl would look like a blank cell).
                    "Global.text_score": 0.0,
                    # Pages arrive already sized by the normaliser; do not let
                    # RapidOCR shrink them again.
                    "Global.max_side_len": 4096,
                })
                _quiet_logging()
    return _engine


def _boxes_from(result) -> List[TextBox]:
    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if boxes is None or txts is None:
        return []
    out = []
    for quad, text, score in zip(boxes, txts, scores):
        text = (text or "").strip()
        if text:
            out.append(TextBox(text=text, score=float(score),
                               quad=np.asarray(quad, dtype=np.float32).reshape(4, 2)))
    return out


def read_text(image_bgr: np.ndarray) -> List[TextBox]:
    """Detect and recognise every text line in a BGR image."""
    engine = get_engine()
    with _engine_lock:
        result = engine(image_bgr, use_det=True, use_cls=True, use_rec=True)
    return _boxes_from(result)


def detect_lines(image_bgr: np.ndarray) -> List[np.ndarray]:
    """Text-line quads only (no recognition): cheap, used to find the page
    orientation and skew."""
    engine = get_engine()
    with _engine_lock:
        result = engine(image_bgr, use_det=True, use_cls=False, use_rec=False)
    boxes = getattr(result, "boxes", None)
    if boxes is None:
        return []
    return [np.asarray(b, dtype=np.float32).reshape(4, 2) for b in boxes]


def recognise_crops(crops: Sequence[np.ndarray]) -> List[Tuple[str, float]]:
    """Recognise already-cropped single text lines (no detection).

    All crops go through the recogniser as one batch (about twice as fast as
    one call per crop); if this RapidOCR version lacks the batch method, each
    crop is recognised on its own."""
    engine = get_engine()
    usable = [i for i, c in enumerate(crops)
              if c is not None and c.size and min(c.shape[:2]) >= 4]
    out: List[Tuple[str, float]] = [("", 0.0)] * len(crops)
    if not usable:
        return out
    with _engine_lock:
        try:
            result = engine.recognize_txt([crops[i] for i in usable])
            pairs = list(zip(result.txts, result.scores))
            if len(pairs) != len(usable):
                raise ValueError("batch size mismatch")
        except Exception:  # noqa: BLE001 - fall back to the public per-image call
            pairs = []
            for i in usable:
                result = engine(crops[i], use_det=False, use_cls=False, use_rec=True)
                txts = getattr(result, "txts", None) or ("",)
                scores = getattr(result, "scores", None) or (0.0,)
                pairs.append((txts[0], scores[0]))
    for i, (text, score) in zip(usable, pairs):
        out[i] = ((text or "").strip(), float(score))
    return out


def warm_up() -> Optional[float]:
    """Load the models ahead of the first request (optional)."""
    import time
    start = time.perf_counter()
    read_text(np.full((64, 256, 3), 255, np.uint8))
    return time.perf_counter() - start
