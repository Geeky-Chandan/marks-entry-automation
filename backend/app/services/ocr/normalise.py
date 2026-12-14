"""Make every page look like a flat, upright scan before reading it.

Phone photos of a mark sheet are taken at an angle, on a desk, sometimes
sideways. OCR and - more importantly - the row grouping that follows work far
better on a flat, upright page, so each page goes through:

1. **Sheet detection + perspective warp.** The paper is the largest bright
   four-cornered region. If one is found confidently it is warped to a
   rectangle (taken from the full-resolution photo, so no detail is lost);
   otherwise (flatbed scans, screenshots, photos cropped to the paper) the
   whole image is used.
2. **Resize** so the long side is at most ``max_side`` pixels: enough for
   handwriting, and it keeps OCR around a few seconds per page. Small
   pictures (photos forwarded over messaging apps) are enlarged to that
   size, which the text detector handles much better.
3. **Orientation + skew probe.** A cheap text-line detection on a small copy
   says whether the lines run across or down the page (0/180 vs 90/270), and
   the angle of the long lines gives the residual skew. Up/down is then
   settled by recognising a few lines both ways round and keeping the
   orientation the model reads with more confidence. (RapidOCR's own
   classifier only flips single lines, it cannot turn a whole page.)
4. **Rotate + deskew**, filling the new corners with the paper colour.

Everything returns BGR arrays (OpenCV / RapidOCR convention).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from . import recognizer

SHEET_PROBE_SIDE = 800       # px, for finding the paper outline
ORIENT_PROBE_SIDE = 1100     # px, for the orientation / skew text probe
MAX_DESKEW_DEG = 12.0
ENLARGE_BELOW = 0.85         # pages smaller than this share of max_side are enlarged


@dataclass
class NormalisedPage:
    image: np.ndarray                 # BGR, what OCR reads and boxes refer to
    rotation: int = 0                 # degrees counter-clockwise applied (0/90/180/270)
    skew: float = 0.0                 # degrees of residual skew removed
    sheet_found: bool = False         # perspective-warped to the paper outline
    steps: List[str] = field(default_factory=list)


# ------------------------------------------------------------------ helpers

def downscale(img: np.ndarray, max_side: int) -> Tuple[np.ndarray, float]:
    """Shrink (never enlarge) so the long side is <= max_side."""
    h, w = img.shape[:2]
    scale = min(1.0, max_side / float(max(h, w)))
    if scale >= 1.0:
        return img, 1.0
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA), scale


def order_corners(pts: np.ndarray) -> np.ndarray:
    """4 points -> top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()           # y - x
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _interior_angles(quad: np.ndarray) -> List[float]:
    angles = []
    for i in range(4):
        a, b, c = quad[i - 1], quad[i], quad[(i + 1) % 4]
        v1, v2 = a - b, c - b
        cos = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
        angles.append(math.degrees(math.acos(max(-1.0, min(1.0, cos)))))
    return angles


def paper_colour(img: np.ndarray) -> Tuple[int, int, int]:
    """A bright, common colour of the page: used to fill borders after rotation."""
    small, _ = downscale(img, 200)
    flat = small.reshape(-1, 3).astype(np.float32)
    bright = flat[flat.sum(axis=1) >= np.percentile(flat.sum(axis=1), 70)]
    colour = np.median(bright if len(bright) else flat, axis=0)
    return tuple(int(v) for v in colour)


# ---------------------------------------------------------- sheet outline

def find_sheet(img: np.ndarray) -> Optional[np.ndarray]:
    """Corners (tl, tr, br, bl, in ``img`` pixels) of the sheet of paper, or
    None when there is no confident four-cornered paper outline - e.g. a
    flatbed scan or a screenshot, where the whole image already is the page.

    The paper is found as the largest bright blob (Otsu threshold on a blurred
    small copy, holes from the writing closed morphologically). Its convex
    hull is simplified to four corners; the result is only trusted if it is
    big, convex, roughly rectangular and clearly brighter than its
    surroundings, because a wrong warp is much worse than no warp.
    """
    small, scale = downscale(img, SHEET_PROBE_SIDE)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (7, 7), 0)
    _, mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    blob = max(contours, key=cv2.contourArea)
    hull = cv2.convexHull(blob)
    perimeter = cv2.arcLength(hull, True)
    quad = None
    for eps in (0.01, 0.02, 0.03, 0.04, 0.06):
        approx = cv2.approxPolyDP(hull, eps * perimeter, True)
        if len(approx) == 4:
            quad = order_corners(approx)
            break
    if quad is None:
        return None
    h, w = gray.shape
    area = cv2.contourArea(quad)
    if not (0.20 * w * h <= area <= 0.96 * w * h):
        return None                       # tiny blob, or (nearly) the whole frame
    if not cv2.isContourConvex(quad.astype(np.int32).reshape(-1, 1, 2)):
        return None
    margin = 0.015 * max(w, h)
    on_frame = sum(1 for x, y in quad
                   if x <= margin or y <= margin or x >= w - 1 - margin or y >= h - 1 - margin)
    if on_frame >= 3:
        # The "sheet" is cut by the frame on two or more sides: this is a
        # screenshot (bright area under a coloured app bar) or a photo cropped
        # to the paper. There is no outline to flatten - keep the whole image.
        return None
    if any(a < 55 or a > 125 for a in _interior_angles(quad)):
        return None
    inside = np.zeros_like(gray)
    cv2.fillConvexPoly(inside, quad.astype(np.int32), 255)
    ring = cv2.dilate(inside, np.ones((25, 25), np.uint8)) & ~inside
    if ring.sum() == 0:
        return None
    if float(gray[inside > 0].mean()) - float(gray[ring > 0].mean()) < 30:
        return None                       # not clearly a bright sheet on a darker ground
    return quad / scale


def warp_sheet(img: np.ndarray, quad: np.ndarray, max_side: int) -> np.ndarray:
    """Perspective-correct the sheet into an upright rectangle whose long side
    is at most max_side. The photo is first shrunk with area averaging (so the
    warp does not alias), then warped at about 1:1."""
    tl, tr, br, bl = quad
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    scale = min(1.0, max_side / max(width, height))
    src_img, pre = downscale(img, int(round(max(img.shape[:2]) * scale)) or 1)
    src = (quad * pre).astype(np.float32)
    out_w, out_h = int(round(width * scale)), int(round(height * scale))
    # Trim a hair inside the detected edge so no desk shows along the border.
    inset = 0.004 * max(out_w, out_h)
    dst = np.array([[-inset, -inset], [out_w - 1 + inset, -inset],
                    [out_w - 1 + inset, out_h - 1 + inset], [-inset, out_h - 1 + inset]],
                   dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(src_img, matrix, (out_w, out_h), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_REPLICATE)


# --------------------------------------------------- orientation and skew

def rotate_points(pts: np.ndarray, k: int, w: int, h: int) -> np.ndarray:
    """Where points land after ``np.rot90(img, k)`` (counter-clockwise)."""
    pts = np.asarray(pts, dtype=np.float32).copy()
    for _ in range(k % 4):
        x, y = pts[..., 0].copy(), pts[..., 1].copy()
        pts[..., 0], pts[..., 1] = y, (w - 1) - x
        w, h = h, w
    return pts


def _line_direction(quad: np.ndarray) -> Tuple[float, float, float]:
    """(length, width, angle in degrees of the long side, in [-90, 90))."""
    e1 = quad[1] - quad[0]
    e2 = quad[2] - quad[1]
    l1, l2 = float(np.linalg.norm(e1)), float(np.linalg.norm(e2))
    long_edge = e1 if l1 >= l2 else e2
    angle = math.degrees(math.atan2(float(long_edge[1]), float(long_edge[0])))
    angle = (angle + 90.0) % 180.0 - 90.0
    return max(l1, l2), min(l1, l2), angle


def estimate_orientation(quads: List[np.ndarray]) -> Tuple[Optional[bool], float]:
    """From text-line quads: (lines run vertically?, median skew in degrees of
    the horizontal lines). ``None`` when there are too few elongated lines to
    tell."""
    horizontal, vertical = [], []
    for q in quads:
        length, width, angle = _line_direction(q)
        if width <= 0 or length < 2.0 * width:
            continue                      # short words like "28" tell nothing
        if abs(angle) <= 45:
            horizontal.append((length, angle))
        else:
            vertical.append((length, angle))
    weight_h = sum(l for l, _ in horizontal)
    weight_v = sum(l for l, _ in vertical)
    if len(horizontal) + len(vertical) < 3:
        return None, 0.0
    is_vertical = weight_v > 1.5 * weight_h
    lines = vertical if is_vertical else horizontal
    if is_vertical:
        lines = [(l, (a - 90.0) if a > 0 else (a + 90.0)) for l, a in lines]
    lines.sort(key=lambda t: t[1])
    total, acc, skew = sum(l for l, _ in lines), 0.0, 0.0
    for length, angle in lines:          # length-weighted median angle
        acc += length
        if acc >= total / 2:
            skew = angle
            break
    return is_vertical, skew


def _crop_axis_aligned(img: np.ndarray, quad: np.ndarray, pad: int = 3) -> np.ndarray:
    h, w = img.shape[:2]
    x0 = max(0, int(quad[:, 0].min()) - pad)
    x1 = min(w, int(math.ceil(quad[:, 0].max())) + pad)
    y0 = max(0, int(quad[:, 1].min()) - pad)
    y1 = min(h, int(math.ceil(quad[:, 1].max())) + pad)
    return img[y0:y1, x0:x1]


def upside_down(img: np.ndarray, quads: List[np.ndarray], samples: int = 8) -> bool:
    """True if the text reads better turned by 180 degrees.

    The longest detected lines are recognised as they are and rotated by
    180 degrees; whichever way gives the higher mean confidence wins. Long
    lines are used because a single digit like '6' reads fine both ways."""
    ranked = sorted(quads, key=lambda q: -_line_direction(q)[0])[:samples]
    crops = [_crop_axis_aligned(img, q) for q in ranked]
    crops = [c for c in crops if c.size and min(c.shape[:2]) >= 8]
    if len(crops) < 2:
        return False
    flipped = [cv2.rotate(c, cv2.ROTATE_180) for c in crops]
    reads = recognizer.recognise_crops(crops + flipped)
    upright = np.array([score for _, score in reads[:len(crops)]])
    turned = np.array([score for _, score in reads[len(crops):]])
    # Turning a correct page upside down ruins every later step, so it takes
    # a clear win: better on average *and* on most of the lines.
    return (float(turned.mean()) > float(upright.mean()) + 0.1
            and int((turned > upright).sum()) > len(crops) / 2)


def rotate_bound(img: np.ndarray, angle_deg: float, fill: Tuple[int, int, int]) -> np.ndarray:
    """Rotate by a small angle (counter-clockwise positive, OpenCV
    convention) without cutting corners off; new area filled with paper."""
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle_deg, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_w, new_h = int(h * sin + w * cos), int(h * cos + w * sin)
    matrix[0, 2] += new_w / 2.0 - w / 2.0
    matrix[1, 2] += new_h / 2.0 - h / 2.0
    return cv2.warpAffine(img, matrix, (new_w, new_h), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=fill)


# ------------------------------------------------------- ruled-line removal

def remove_ruled_lines(img: np.ndarray, min_run_frac: float = 0.05,
                       ink_contrast: float = 0.30) -> np.ndarray:
    """Erase faint printed rules (exercise-book lines, light table borders)
    where they do not touch pen strokes.

    Teachers write on ruled paper and the rules often run straight through
    the digits; OCR then reads a '27' crossed by a line as 'EC'. A pixel is
    erased when it belongs to a long horizontal run of darker-than-paper
    pixels, is only faintly darker than the paper (a printed rule, not ink)
    and is not right next to ink - so strokes keep their full shape where a
    rule crosses them (erasing up to the stroke edge cuts glyphs and makes
    things worse). The page geometry is unchanged, so boxes found on the
    cleaned copy fit the original image."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(9, int(0.012 * max(img.shape[:2])) | 1)
    paper = cv2.morphologyEx(img, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))  # local paper
    paper_gray = cv2.cvtColor(paper, cv2.COLOR_BGR2GRAY).astype(np.float32)
    darkness = (paper_gray - gray) / np.maximum(paper_gray, 1.0)
    marked = (darkness > 0.06).astype(np.uint8)
    run = max(15, int(min_run_frac * img.shape[1]))
    rules = cv2.morphologyEx(marked, cv2.MORPH_OPEN, np.ones((1, run), np.uint8))
    if not rules.any():
        return img
    rules = cv2.dilate(rules, np.ones((3, 1), np.uint8))           # anti-aliased edges
    ink = (darkness >= ink_contrast).astype(np.uint8)
    near_ink = cv2.dilate(ink, np.ones((3, 3), np.uint8)) > 0
    erase = (rules > 0) & ~near_ink
    out = img.copy()
    out[erase] = paper[erase]
    return out


# ------------------------------------------------------------------- main

def enlarge(img: np.ndarray, max_side: int) -> Tuple[np.ndarray, float]:
    """Blow a small page up so its long side is ``max_side``.

    Photos forwarded over messaging apps arrive at ~1280-1600 px. The text
    detector then sees letters only a dozen pixels high, splits or misses
    them, and the reader confuses 0/2, 3/8 and similar. Enlarging the page
    adds no detail, but in tests on such copies it removed most misreads
    (for about half a second more per page)."""
    h, w = img.shape[:2]
    if max(h, w) >= ENLARGE_BELOW * max_side:
        return img, 1.0
    scale = max_side / float(max(h, w))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_CUBIC), scale


def normalise_page(rgb: np.ndarray, max_side: int = 2200, *, detect_sheet: bool = True,
                   fix_orientation: bool = True, deskew: bool = True,
                   enlarge_small: bool = True, min_skew_deg: float = 0.3) -> NormalisedPage:
    """Flat, upright, size-limited BGR page ready for OCR (see module doc)."""
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    steps: List[str] = []
    if enlarge_small:
        # Before flattening: one resampling of the small photo, and the warp
        # then works on the enlarged pixels (better than enlarging the
        # flattened page, which resamples twice).
        bgr, scale = enlarge(bgr, max_side)
        if scale > 1.0:
            steps.append(f"small picture enlarged to {bgr.shape[1]}x{bgr.shape[0]}")
    quad = find_sheet(bgr) if detect_sheet else None
    if quad is not None:
        page = warp_sheet(bgr, quad, max_side)
        steps.append("sheet outline found and flattened")
    else:
        page, scale = downscale(bgr, max_side)
        if scale < 1.0:
            steps.append(f"downscaled to {page.shape[1]}x{page.shape[0]}")
    result = NormalisedPage(image=page, sheet_found=quad is not None, steps=steps)
    if not (fix_orientation or deskew):
        return result

    probe, probe_scale = downscale(page, ORIENT_PROBE_SIDE)
    quads = recognizer.detect_lines(probe)
    is_vertical, skew = estimate_orientation(quads)
    if is_vertical is None:
        return result
    k = 0
    if fix_orientation:
        h, w = page.shape[:2]
        quads_full = [q / probe_scale for q in quads]
        if is_vertical:
            k = 1                                   # make the lines horizontal first
            page = np.ascontiguousarray(np.rot90(page, 1))
            quads_full = [order_corners(rotate_points(q, 1, w, h)) for q in quads_full]
        if upside_down(page, quads_full):
            k = (k + 2) % 4
            page = np.ascontiguousarray(np.rot90(page, 2))
        if k:
            steps.append(f"turned {90 * k} degrees")
    elif is_vertical:
        skew = 0.0
    # estimate_orientation folds vertical lines so the angle it returns is
    # already the slope the lines have after the quarter turn, and a half
    # turn does not change a slope - so ``skew`` holds for the turned page.
    if deskew and min_skew_deg <= abs(skew) <= MAX_DESKEW_DEG:
        # Image y grows downwards, so a line sloping down to the right has a
        # positive angle and needs a positive (counter-clockwise) rotation.
        page = rotate_bound(page, skew, paper_colour(page))
        steps.append(f"straightened by {skew:.1f} degrees")
    else:
        skew = 0.0
    result.image = page
    result.rotation = 90 * k
    result.skew = skew
    result.steps = steps
    return result
