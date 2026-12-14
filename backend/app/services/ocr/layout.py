"""Find the mark table on a page and group OCR boxes into rows and columns.

OCR returns loose text boxes; a mark sheet is a grid. Getting the grid right
matters more than reading any single digit: a mark attached to the wrong row
goes to the wrong student. The approach:

* **Header line.** A text line naming two or more columns (S.No, Enrollment
  No., Name, Marks, ... - see ``fields.HEADER_PHRASES``) fixes where the
  table starts and which column is which. Lines above it are the title.
* **Column boundaries** are placed in the empty vertical gaps between the
  values written under neighbouring header labels (a coverage profile of the
  boxes below the header), so it does not matter whether a teacher writes
  values left-aligned or centred under a label. Without a header, the gaps
  alone split the columns and each column is named by its content
  (11-digit numbers -> enrollment, words -> name, small numbers -> marks,
  1, 2, 3... at the far left -> serial number).
* **Rows** are anchored on the most reliable column (enrollment, else name,
  else serial number): every anchor line is one row. Rows on a photographed
  page are rarely perfectly level, so the common baseline slope is fitted to
  all boxes, and every other box is attached to the *nearest* row line at its
  own x position. A box is used once; a cell with nothing near its row line
  stays empty - a value is never pulled up from the next line. Values that
  sit far from any row line start a row of their own (e.g. a line whose
  enrollment number could not be read at all), so they are not lost.

Everything here is geometry on ``TextBox`` objects; it never looks at pixels.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import fields
from .recognizer import TextBox

ROLE_PRIORITY = ("enrollment", "name", "sno", "marks")   # anchor preference


@dataclass
class Column:
    role: str                  # 'sno' | 'enrollment' | 'name' | 'marks' | 'other'
    x0: float
    x1: float
    label: str = ""            # header text, if the column has one


@dataclass
class TableRow:
    """One student line. Its row line passes through (x_ref, y_ref) with the
    given slope; every cell value was the nearest box to that line."""
    y_ref: float
    x_ref: float
    slope: float
    cells: Dict[str, List[TextBox]] = field(default_factory=dict)
    anchored: bool = True                              # False: started by a stray value
    offsets: Dict[str, float] = field(default_factory=dict)   # role -> worst |distance| / pitch

    def y_at(self, x: float) -> float:
        return self.y_ref + self.slope * (x - self.x_ref)

    def boxes(self) -> List[TextBox]:
        return [b for bs in self.cells.values() for b in bs]

    def rect(self) -> List[float]:
        bs = self.boxes()
        return [round(min(b.x0 for b in bs), 1), round(min(b.y0 for b in bs), 1),
                round(max(b.x1 for b in bs), 1), round(max(b.y1 for b in bs), 1)]


@dataclass
class PageTable:
    rows: List[TableRow]
    columns: List[Column]
    title_lines: List[str]
    header_found: bool
    anchor_role: Optional[str]
    slope: float
    pitch: float
    warnings: List[str] = field(default_factory=list)


# ================================================================ helpers

def median_height(boxes: Sequence[TextBox]) -> float:
    return float(np.median([b.h for b in boxes])) if boxes else 40.0


def text_slope(boxes: Sequence[TextBox]) -> float:
    """Median slope (dy/dx) of long text lines, from their detected quads."""
    slopes = []
    for b in boxes:
        if b.w < 2.5 * max(b.h, 1.0):
            continue
        q = b.quad
        dx = ((q[1, 0] - q[0, 0]) + (q[2, 0] - q[3, 0])) / 2.0
        dy = ((q[1, 1] - q[0, 1]) + (q[2, 1] - q[3, 1])) / 2.0
        if dx > 0:
            slopes.append(dy / dx)
    return float(np.median(slopes)) if slopes else 0.0


def level_y(b: TextBox, slope: float) -> float:
    """The box centre's y on a page where rows were made exactly level."""
    return b.cy - slope * b.cx


def group_lines(boxes: Sequence[TextBox], slope: float = 0.0,
                tolerance: float = 0.5) -> List[List[TextBox]]:
    """Cluster boxes into text lines (top to bottom, each left to right)."""
    if not boxes:
        return []
    limit = tolerance * median_height(boxes)
    ordered = sorted(boxes, key=lambda b: level_y(b, slope))
    lines: List[List[TextBox]] = [[ordered[0]]]
    centre = level_y(ordered[0], slope)
    for b in ordered[1:]:
        y = level_y(b, slope)
        if abs(y - centre) <= limit:
            lines[-1].append(b)
            centre = float(np.mean([level_y(x, slope) for x in lines[-1]]))
        else:
            lines.append([b])
            centre = y
    return [sorted(line, key=lambda b: b.x0) for line in lines]


def line_text(line: Sequence[TextBox]) -> str:
    return "  ".join(b.text for b in sorted(line, key=lambda b: b.x0))


def split_box(b: TextBox, cuts: Sequence[Tuple[int, int]]) -> List[TextBox]:
    """Sub-boxes for character ranges of a box's text. OCR boxes have no
    per-character positions, so x is shared out in proportion to characters -
    good enough to tell which column a word belongs to."""
    n = max(1, len(b.text))
    out = []
    for start, end in cuts:
        x0 = b.x0 + b.w * start / n
        x1 = b.x0 + b.w * end / n
        quad = np.array([[x0, b.y0], [x1, b.y0], [x1, b.y1], [x0, b.y1]], dtype=np.float32)
        out.append(TextBox(text=b.text[start:end].strip(), score=b.score, quad=quad,
                           meta={"split_from": b.text}))
    return out


def _coverage(boxes: Sequence[TextBox], width: int) -> np.ndarray:
    cover = np.zeros(max(1, width), dtype=np.int32)
    for b in boxes:
        x0, x1 = max(0, int(b.x0)), min(width, int(np.ceil(b.x1)))
        if x1 > x0:
            cover[x0:x1] += 1
    return cover


def _gap_in(cover: np.ndarray, lo: float, hi: float) -> Optional[float]:
    """Middle of the widest least-covered run of x in [lo, hi)."""
    lo, hi = max(0, int(lo)), min(len(cover), int(np.ceil(hi)))
    if hi - lo < 2:
        return None
    seg = cover[lo:hi]
    floor = seg.min()
    best, run_start, best_span = None, None, 0
    for i, value in enumerate(np.append(seg, floor + 1)):
        if value == floor and run_start is None:
            run_start = i
        elif value != floor and run_start is not None:
            if i - run_start > best_span:
                best_span, best = i - run_start, lo + (run_start + i) / 2.0
            run_start = None
    return best


def _gaps(cover: np.ndarray, min_width: float, threshold: int = 0) -> List[Tuple[int, int]]:
    """Runs of x with coverage <= threshold, at least min_width wide."""
    runs, start = [], None
    for x, value in enumerate(np.append(cover, threshold + 1)):
        if value <= threshold and start is None:
            start = x
        elif value > threshold and start is not None:
            if x - start >= min_width:
                runs.append((start, x))
            start = None
    return runs


# ================================================================= header

@dataclass
class HeaderLine:
    boxes: List[TextBox]
    anchors: List[Tuple[str, float, float, str]]    # (role, x0, x1, label)
    y0: float                                       # header line: y = y0 + slope * x
    slope: float
    height: float                                   # text height of the labels

    def y_at(self, x: float) -> float:
        return self.y0 + self.slope * x

    def below(self, b: TextBox) -> bool:
        """Is the box under the header line (at its own x)?"""
        return b.cy > self.y_at(b.cx) + 0.5 * self.height

    def above(self, b: TextBox) -> bool:
        return b.cy < self.y_at(b.cx) - 0.5 * self.height


def _data_like(b: TextBox, profile: fields.EnrollmentProfile) -> bool:
    """A value that typically fills a table cell (not a heading or title)."""
    return fields.looks_like_enrollment(b.text, profile) or fields.is_marks_like(b.text)


def _header_anchors(boxes: Sequence[TextBox], height: float
                    ) -> Tuple[List[Tuple[str, float, float, str]], float]:
    """Column labels named by a group of boxes: ([(role, x0, x1, label)],
    purity), purity being the share of the labelled boxes' characters that
    are label words (a title like 'Max Marks: 40' is impure)."""
    anchors: List[Tuple[str, float, float, str]] = []
    label_chars = total_chars = 0
    for b in boxes:
        spans = fields.header_roles_in(b.text)
        if not spans:
            continue
        total_chars += sum(c.isalnum() for c in b.text)
        label_chars += sum(sum(c.isalnum() for c in b.text[s:e]) for _, s, e in spans)
        for part, (role, _, _) in zip(split_box(b, [(s, e) for _, s, e in spans]), spans):
            anchors.append((role, part.x0, part.x1, part.text))
    anchors.sort(key=lambda a: a[1])
    # 'Enrollment' and 'No.' read as two boxes: a bare 'No.' (or '#') right
    # after another label belongs to it, it is not a serial-number column.
    merged: List[Tuple[str, float, float, str]] = []
    for a in anchors:
        bare = re.sub(r"[^a-z#]", "", a[3].lower()) in ("no", "#", "number")
        if bare and merged and a[1] - merged[-1][2] < 1.5 * height:
            prev = merged[-1]
            merged[-1] = (prev[0], prev[1], max(prev[2], a[2]), f"{prev[3]} {a[3]}")
        else:
            merged.append(a)
    return merged, label_chars / max(1, total_chars)


def find_header(lines: Sequence[Sequence[TextBox]], slope: float,
                profile: Optional[fields.EnrollmentProfile] = None) -> Optional[HeaderLine]:
    """The line of column labels, if any.

    A candidate names at least two different columns. It may be one text line
    or two neighbouring ones (labels written on two lines - 'Enrollment' over
    'No.' - or not quite level). The candidate naming the most columns wins;
    a title such as 'Subject Name: ...   Max Marks: 40' can also name two,
    so a candidate also scores for being made of bare labels and for being
    followed by table values (enrollment numbers, marks) - a real header is,
    a title is not. A box naming several columns at once ('S.No Enrollment
    No.') is split between them; other words on the header line become
    unnamed columns, so e.g. a 'Remarks' column is not read as marks."""
    profile = profile or fields.EnrollmentProfile()
    best: Optional[HeaderLine] = None
    best_score = 0.0
    for index, line in enumerate(lines):
        h = median_height(line)
        bands = [(list(line), index + 1)]
        if index + 1 < len(lines):
            nxt = lines[index + 1]
            gap = (np.mean([level_y(b, slope) for b in nxt])
                   - np.mean([level_y(b, slope) for b in line]))
            labels = [b for b in nxt if fields.header_roles_in(b.text)]
            if gap <= 1.2 * h and labels:
                # Only the labels join: the rest of that line may be the
                # first student row (a tilted header can share its line).
                bands.append((list(line) + labels, index + 1))
        for band, after in bands:
            anchors, purity = _header_anchors(band, h)
            roles = {a[0] for a in anchors}
            if len(roles) < 2:
                continue
            below = lines[after:after + 3]
            followed = sum(1 for nxt in below if any(_data_like(b, profile) for b in nxt))
            score = (len(roles) + (0.5 if "marks" in roles else 0.0) + 0.5 * purity
                     + 0.5 * followed / 3.0)
            if score <= best_score + 1e-9:
                continue
            covered = [(a[1], a[2]) for a in anchors]
            for b in band:
                if not fields.header_roles_in(b.text) and \
                        not any(x0 - 5 <= b.cx <= x1 + 5 for x0, x1 in covered):
                    anchors.append(("other", b.x0, b.x1, b.text))
            # One column per role: keep the first, later repeats become 'other'.
            seen, unique = set(), []
            for a in sorted(anchors, key=lambda a: a[1]):
                if a[0] in seen and a[0] != "other":
                    a = ("other",) + a[1:]
                seen.add(a[0])
                unique.append(a)
            labelled = [b for b in band if fields.header_roles_in(b.text)]
            xs = np.array([b.cx for b in labelled])
            ys = np.array([b.cy for b in labelled])
            line_slope = slope
            if len(labelled) >= 2 and xs.max() - xs.min() > 4 * h:
                line_slope = float(np.polyfit(xs, ys, 1)[0])
                if abs(line_slope - slope) > 0.1:
                    line_slope = slope        # implausible: keep the page slope
            y0 = float(np.mean(ys - line_slope * xs))
            best_score = score
            best = HeaderLine(boxes=list(band), anchors=unique, y0=y0, slope=line_slope,
                              height=float(median_height(labelled)))
    return best


# ================================================================ columns

def _content_role(boxes: Sequence[TextBox], profile: fields.EnrollmentProfile,
                  leftmost: bool) -> str:
    if not boxes:
        return "other"
    boxes = sorted(boxes, key=lambda b: b.cy)
    n = len(boxes)
    enr = sum(fields.looks_like_enrollment(b.text, profile) for b in boxes)
    name = sum(fields.looks_like_name(b.text) and not fields.header_role(b.text, fuzzy=False)
               for b in boxes)
    nums = [fields.classify_marks_token(b.text.replace(" ", "")).value
            for b in boxes if fields.is_marks_like(b.text)]
    if enr >= 0.5 * n:
        return "enrollment"
    if name >= 0.5 * n:
        return "name"
    if len(nums) >= 0.5 * n:
        ints = [int(v) for v in nums if v.isdigit()]
        sequential = sum(1 for a, b in zip(ints, ints[1:]) if b == a + 1)
        if leftmost and ints and sequential >= 0.6 * max(1, len(ints) - 1):
            return "sno"
        return "marks"
    return "other"


def columns_from_header(header: HeaderLine, data: Sequence[TextBox], width: int,
                        profile: fields.EnrollmentProfile) -> List[Column]:
    anchors = sorted(header.anchors, key=lambda a: a[1])
    usable = [b for b in data if b.w < 0.5 * width]
    cover = _coverage(usable, width)
    bounds = []
    for (_, a0, a1, _), (_, b0, _, _) in zip(anchors, anchors[1:]):
        lo, hi = (a0 + a1) / 2.0, max(b0, (a0 + a1) / 2.0 + 2)
        cut = _gap_in(cover, lo, hi)
        bounds.append(cut if cut is not None else (a1 + b0) / 2.0)
    edges = [0.0] + bounds + [float(width)]
    columns = [Column(role=a[0], x0=edges[i], x1=edges[i + 1], label=a[3])
               for i, a in enumerate(anchors)]
    # Values left of the first label with a clear gap before the first
    # column's values: an unlabelled serial-number column (common on
    # screenshots and typed lists).
    first = columns[0]
    h = median_height(usable)
    named = {c.role for c in columns}
    gaps = [g for g in _gaps(cover, 0.4 * h) if g[1] <= (anchors[0][1] + anchors[0][2]) / 2.0]
    for g0, g1 in reversed(gaps):
        left = [b for b in usable if b.cx < g0]
        if left:
            role = _content_role(left, profile, leftmost=True)
            if role not in ("sno", "enrollment", "name") or role in named:
                role = "other"
            columns.insert(0, Column(role=role, x0=0.0, x1=(g0 + g1) / 2.0))
            first.x0 = (g0 + g1) / 2.0
            break
    return columns


def columns_from_content(data: Sequence[TextBox], width: int,
                         profile: fields.EnrollmentProfile) -> List[Column]:
    usable = [b for b in data if b.w < 0.5 * width]
    if not usable:
        return []
    cover = _coverage(usable, width)
    h = median_height(usable)
    gaps = _gaps(cover, 0.5 * h)
    cuts = [0.0] + [(g0 + g1) / 2.0 for g0, g1 in gaps if 0 < g0 and g1 < width] + [float(width)]
    columns = []
    for x0, x1 in zip(cuts, cuts[1:]):
        inside = [b for b in usable if x0 <= b.cx < x1]
        if inside:
            columns.append(Column(role="", x0=x0, x1=x1))
    for i, col in enumerate(columns):
        inside = [b for b in usable if col.x0 <= b.cx < col.x1]
        col.role = _content_role(inside, profile, leftmost=(i == 0))
    # Neighbouring columns of the same kind (first and last names written
    # apart) are one column.
    merged: List[Column] = []
    for col in columns:
        if merged and merged[-1].role == col.role and col.role in ("name", "enrollment"):
            merged[-1].x1 = col.x1
        else:
            merged.append(col)
    marks = [c for c in merged if c.role == "marks"]
    for extra in marks[:-1]:          # several number columns: the right-most is marks
        extra.role = "other"
    return merged


def assign_to_columns(boxes: Sequence[TextBox], columns: Sequence[Column]
                      ) -> List[Tuple[str, TextBox]]:
    """(role, box) for each box; a box that clearly straddles a column
    boundary and has several words is split between the columns."""
    out: List[Tuple[str, TextBox]] = []

    def column_of(x: float) -> Column:
        for col in columns:
            if col.x0 <= x < col.x1:
                return col
        return columns[0] if x < columns[0].x0 else columns[-1]

    for b in boxes:
        words = [(m.start(), m.end()) for m in re.finditer(r"\S+", b.text)]
        straddles = [c for c in columns if min(b.x1, c.x1) - max(b.x0, c.x0) > 0.25 * b.w]
        if len(straddles) > 1 and len(words) > 1:
            # Consecutive words that land in the same column stay together.
            groups: List[Tuple[Column, int, int]] = []
            for (start, end), part in zip(words, split_box(b, words)):
                col = column_of(part.cx)
                if groups and groups[-1][0] is col:
                    groups[-1] = (col, groups[-1][1], end)
                else:
                    groups.append((col, start, end))
            for col, start, end in groups:
                out.append((col.role, split_box(b, [(start, end)])[0]))
        else:
            out.append((column_of(b.cx).role, b))
    return out


# =================================================================== rows

def _is_anchor(role: str, b: TextBox, profile: fields.EnrollmentProfile) -> bool:
    if role == "enrollment":
        return fields.looks_like_enrollment(b.text, profile)
    if role == "name":
        return fields.looks_like_name(b.text) and not fields.is_footer_text(b.text)
    if role == "sno":
        return bool(re.fullmatch(r"\d{1,3}[.)]?", b.text.strip()))
    if role == "marks":
        return fields.is_marks_like(b.text)
    return False


def choose_anchor(by_role: Dict[str, List[TextBox]], profile: fields.EnrollmentProfile
                  ) -> Optional[str]:
    counts = {role: sum(_is_anchor(role, b, profile) for b in by_role.get(role, []))
              for role in ROLE_PRIORITY}
    most = max(counts.values()) if counts else 0
    if most == 0:
        return None
    for role in ROLE_PRIORITY:
        if counts[role] >= max(2, 0.6 * most) or (counts[role] == most and most < 2):
            return role
    return None


def _fit_slope(anchor_lines: List[List[TextBox]], others: Sequence[TextBox],
               slope0: float, pitch: float) -> float:
    """Common row slope that puts the other boxes closest to some row line.

    Searched only within a range that cannot shift a far column by more than
    a third of a row - beyond that, a slope that lands every mark on the
    *next* row would fit just as well."""
    if not others or len(anchor_lines) < 2:
        return slope0
    xs = np.array([b.cx for b in others])
    ys = np.array([b.cy for b in others])
    ax = np.array([np.mean([b.cx for b in line]) for line in anchor_lines])
    reach = max(1.0, float(np.max(np.abs(xs[:, None] - ax[None, :]))))
    span = min(0.08, 0.33 * pitch / reach)
    best, best_cost = slope0, None
    for s in np.linspace(slope0 - span, slope0 + span, 41):
        inter = np.array([np.mean([b.cy - s * b.cx for b in line]) for line in anchor_lines])
        d = np.min(np.abs((ys - s * xs)[:, None] - inter[None, :]), axis=1)
        cost = float(np.minimum(d, 0.5 * pitch).sum()) + 0.01 * pitch * abs(s - slope0) / span
        if best_cost is None or cost < best_cost - 1e-9:
            best, best_cost = float(s), cost
    return best


def _assign(boxes: Sequence[Tuple[str, TextBox]], rows: Sequence[TableRow], pitch: float
            ) -> Tuple[List[Tuple[int, float]], float]:
    """Nearest row line for each box: ([(row index or -1, signed distance)],
    cost). A box further than half a row from every line belongs to none.
    The cost (capped distances) measures how well the row lines fit."""
    out, cost = [], 0.0
    for _, b in boxes:
        if not rows:
            out.append((-1, float("inf")))
            continue
        d = np.array([b.cy - r.y_at(b.cx) for r in rows])
        j = int(np.argmin(np.abs(d)))
        dist = float(d[j])
        cost += min(abs(dist), 0.5 * pitch)
        out.append((j if abs(dist) <= 0.5 * pitch else -1, dist))
    return out, cost


def _refine_slopes(rows: List[TableRow], boxes: Sequence[Tuple[str, TextBox]],
                   pitch: float, width: float, rounds: int = 3) -> None:
    """Let the row slope vary smoothly down the page (keystone in photos).

    A photo taken at an angle, if the paper's outline was not visible to
    flatten it, has rows that slope differently at the top and the bottom;
    one page-wide slope then puts far-away marks a row too high or too low.
    Each assigned box far from its row's anchor tells that row's slope; a
    straight line slope(y) is fitted through all of them (robustly - a box on
    the wrong row is an outlier) and kept only if it fits better."""
    if len(rows) < 4:
        return
    for _ in range(rounds):
        assignment, cost = _assign(boxes, rows, pitch)
        ys, slopes, weights = [], [], []
        for (j, _), (_, b) in zip(assignment, boxes):
            if j < 0:
                continue
            dx = b.cx - rows[j].x_ref
            if abs(dx) < 0.15 * width:
                continue                  # too close to the anchor to tell a slope
            ys.append(rows[j].y_ref)
            slopes.append((b.cy - rows[j].y_ref) / dx)
            weights.append(abs(dx))
        if len(ys) < 4:
            return
        ys_a, sl_a, w_a = np.array(ys), np.array(slopes), np.array(weights)
        keep = np.ones(len(ys_a), dtype=bool)
        coef = None
        for _ in range(3):                # robust straight-line fit
            if keep.sum() < 3:
                return
            coef = np.polyfit(ys_a[keep], sl_a[keep], 1, w=np.sqrt(w_a[keep]))
            resid = sl_a - np.polyval(coef, ys_a)
            mad = float(np.median(np.abs(resid[keep]))) or 1e-4
            keep = np.abs(resid) <= max(3.0 * mad, 0.004)
        old = [r.slope for r in rows]
        for r in rows:
            r.slope = float(np.polyval(coef, r.y_ref))
        _, new_cost = _assign(boxes, rows, pitch)
        if new_cost >= cost - 1e-6:
            for r, s in zip(rows, old):
                r.slope = s
            return


def build_rows(assigned: Sequence[Tuple[str, TextBox]], anchor_role: str, slope: float,
               profile: fields.EnrollmentProfile, width: float = 0.0
               ) -> Tuple[List[TableRow], float, float]:
    """Rows from column-assigned boxes: (rows, page slope, pitch).

    One row per line of anchor boxes; the row lines get the fitted page
    slope, refined into a smooth per-row slope when that fits better; every
    other box joins the nearest row line within half a row."""
    anchors = [b for role, b in assigned if role == anchor_role and _is_anchor(role, b, profile)]
    others = [(role, b) for role, b in assigned
              if not (role == anchor_role and _is_anchor(role, b, profile))
              and role != "other"]
    h = median_height([b for _, b in assigned])
    width = width or max([b.x1 for _, b in assigned] + [1.0])
    anchor_lines = group_lines(anchors, slope, tolerance=0.45)
    inter = sorted(float(np.mean([level_y(b, slope) for b in line])) for line in anchor_lines)
    diffs = [b - a for a, b in zip(inter, inter[1:]) if b - a > 0.5 * h]
    pitch = float(np.median(diffs)) if diffs else 1.6 * h
    slope = _fit_slope(anchor_lines, [b for _, b in others if b.w < 8 * h], slope, pitch)
    anchor_lines = group_lines(anchors, slope, tolerance=0.45)
    rows = [TableRow(y_ref=float(np.mean([b.cy for b in line])),
                     x_ref=float(np.mean([b.cx for b in line])), slope=slope,
                     cells={anchor_role: list(line)}) for line in anchor_lines]
    rows.sort(key=lambda r: r.y_at(0.0))
    if len(rows) >= 2:
        steps = [b.y_at(a.x_ref) - a.y_ref for a, b in zip(rows, rows[1:])]
        steps = [d for d in steps if d > 0.5 * h]
        pitch = float(np.median(steps)) if steps else pitch
    _refine_slopes(rows, [(r, b) for r, b in others if b.w < 8 * h], pitch, width)

    assignment, _ = _assign(others, rows, pitch)
    orphans: List[Tuple[str, TextBox]] = []
    for (j, dist), (role, b) in zip(assignment, others):
        if j < 0:
            orphans.append((role, b))
            continue
        row = rows[j]
        row.cells.setdefault(role, []).append(b)
        row.offsets[role] = max(row.offsets.get(role, 0.0), abs(dist) / pitch)
    # Values far from every row line: group them into rows of their own, so
    # a line whose enrollment could not be read keeps its marks (and is
    # flagged later). Outside the table (above the first row, or more than a
    # row below the last) only lines holding real values count - a stray
    # squiggle or a '/40' under the heading is not a student.
    if orphans:
        lines = group_lines([b for _, b in orphans], slope, tolerance=0.5)
        role_of = {id(b): role for role, b in orphans}
        for line in lines:
            cells: Dict[str, List[TextBox]] = {}
            for b in line:
                cells.setdefault(role_of[id(b)], []).append(b)
            if not any(r in cells for r in ("enrollment", "name", "marks")):
                continue
            x_ref = float(np.mean([b.cx for b in line]))
            y_ref = float(np.mean([b.cy for b in line]))
            before = [r for r in rows if r.anchored and r.y_at(x_ref) < y_ref]
            after = [r for r in rows if r.anchored and r.y_at(x_ref) > y_ref]
            if not before and not (cells.get("enrollment") or cells.get("name")):
                continue          # marks-only line above the first student: a sub-heading
            inside = bool(before) and (bool(after) or
                                       y_ref - max(r.y_at(x_ref) for r in before) <= 1.5 * pitch)
            identifies = any(fields.looks_like_enrollment(b.text, profile)
                             for b in cells.get("enrollment", [])) or \
                any(fields.looks_like_name(b.text) for b in cells.get("name", []))
            if not inside and not identifies:
                continue          # stray number or squiggle outside the table
            near = min(rows, key=lambda r: abs(r.y_at(x_ref) - y_ref)) if rows else None
            rows.append(TableRow(y_ref=y_ref, x_ref=x_ref,
                                 slope=near.slope if near else slope, cells=cells,
                                 anchored=False))
        rows.sort(key=lambda r: r.y_at(width / 2.0))
    for row in rows:
        for role in row.cells:
            row.cells[role].sort(key=lambda b: b.x0)
    return rows, slope, pitch


# ================================================================== page

def _meaningful(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]{3,}", text))


def _drop_repeated_headers(data: Sequence[TextBox], slope: float,
                           profile: fields.EnrollmentProfile) -> List[TextBox]:
    """The column labels written again inside the table (a register that
    continues further down the same page) are not a student."""
    drop = set()
    for line in group_lines(data, slope):
        anchors, purity = _header_anchors(line, median_height(line))
        if len({a[0] for a in anchors}) >= 2 and purity >= 0.6 and not any(
                fields.looks_like_enrollment(b.text, profile) for b in line):
            drop.update(id(b) for b in line)
    return [b for b in data if id(b) not in drop]


def analyse_page(boxes: Sequence[TextBox], width: int, height: int,
                 profile: Optional[fields.EnrollmentProfile] = None) -> PageTable:
    """The table on one page: columns, rows and title lines."""
    profile = profile or fields.EnrollmentProfile()
    boxes = [b for b in boxes if b.text.strip()]
    if not boxes:
        return PageTable([], [], [], False, None, 0.0, 0.0, ["No text was found on the page."])
    slope = text_slope(boxes)
    lines = group_lines(boxes, slope)
    header = find_header(lines, slope, profile)
    warnings: List[str] = []
    h = median_height(boxes)

    if header is not None:
        in_header = {id(b) for b in header.boxes}
        above = [line for line in lines if not any(id(b) in in_header for b in line)
                 and all(header.above(b) for b in line)]
        data = [b for b in boxes if id(b) not in in_header and header.below(b)]
        columns = columns_from_header(header, data, width, profile)
    else:
        # No header: the table is made of lines that hold a mark-like value
        # next to a number or name; the column gaps are measured on them only.
        candidates = []
        for line in lines:
            kinds = set()
            for b in line:
                if fields.is_marks_like(b.text):
                    kinds.add("marks")
                if fields.looks_like_enrollment(b.text, profile):
                    kinds.add("enrollment")
                elif fields.looks_like_name(b.text):
                    kinds.add("name")
            if "marks" in kinds and kinds & {"enrollment", "name"}:
                candidates.append(line)
        if len(candidates) < 2:
            return PageTable([], [], [line_text(l) for l in lines if _meaningful(line_text(l))],
                             False, None, slope, 0.0,
                             ["No table of names or enrollment numbers with marks was found."])
        start = min(level_y(b, slope) for b in candidates[0]) - 0.3 * h
        above = [line for line in lines if np.mean([level_y(b, slope) for b in line]) < start]
        data = [b for b in boxes if level_y(b, slope) >= start]
        columns = columns_from_content([b for line in candidates for b in line], width, profile)
        warnings.append("No column headings were found; columns were recognised from what "
                        "is written in them.")
    title_lines = [line_text(l) for l in above if _meaningful(line_text(l))]

    roles = {c.role for c in columns}
    if not columns or "marks" not in roles:
        return PageTable([], columns, title_lines, header is not None, None, slope, 0.0,
                         warnings + ["No marks column was found on the page."])
    # Footer lines (signatures, dates) and repeated headings are not students.
    data = [b for b in data if not fields.is_footer_text(b.text)
            or fields.looks_like_enrollment(b.text, profile)]
    data = _drop_repeated_headers(data, slope, profile)
    assigned = assign_to_columns(data, columns)
    by_role: Dict[str, List[TextBox]] = {}
    for role, b in assigned:
        by_role.setdefault(role, []).append(b)
    anchor = choose_anchor(by_role, profile)
    if anchor is None:
        return PageTable([], columns, title_lines, header is not None, None, slope, 0.0,
                         warnings + ["No student rows were found under the headings."])
    rows, slope, pitch = build_rows(assigned, anchor, slope, profile, float(width))
    # Drop rows that only hold an unlabelled serial number.
    rows = [r for r in rows if any(r.cells.get(k) for k in ("enrollment", "name", "marks"))]
    return PageTable(rows=rows, columns=columns, title_lines=title_lines,
                     header_found=header is not None, anchor_role=anchor, slope=slope,
                     pitch=pitch, warnings=warnings)
