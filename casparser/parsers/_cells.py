"""Placing a table line's glyphs into columns, shared by the CAMS / KFin
DETAILED and SUMMARY parsers.

Each right-aligned numeric column has a fixed-width zone. A number wider than
its zone still reads whole, because it is placed by where it ends.
"""

from __future__ import annotations

import re
import statistics
from typing import TYPE_CHECKING, List, Optional

from .extract import Char, Line

if TYPE_CHECKING:
    from .cams_detailed import Column


def _word_gap(chars: List[Char]) -> float:
    """x-gap (pts) above which two glyphs belong to different words; the
    same rule as `Line.text`."""
    heights = sorted(c.h for c in chars)
    return max(1.5, 0.6 * heights[len(heights) // 2])


NUMBER_GLYPHS = frozenset("0123456789,.")


def _glyph_runs(chars: List[Char]) -> List[List[Char]]:
    """Group a line's glyphs, left to right, into runs: digits, "," and
    "." with no word gap between them form one run (a number); every
    other glyph is a run of its own. Numbers in neighbouring cells printed
    less than a word gap apart join too."""
    cs = sorted(chars, key=lambda c: c.x0)
    gap = _word_gap(cs) if cs else 0.0
    runs: List[List[Char]] = []
    for c in cs:
        prev = runs[-1][-1] if runs else None
        if (
            prev is not None
            and prev.text in NUMBER_GLYPHS
            and c.text in NUMBER_GLYPHS
            and c.x0 - prev.x1 <= gap
        ):
            runs[-1].append(c)
        else:
            runs.append([c])
    return runs


# A group of exactly two digits between commas only occurs in Indian grouping
# ("1,00,00,000.00"), whose leading group has at most 2 digits; western grouping
# ("12,345,678.00") allows 3.
_INDIAN_GROUP_RE = re.compile(r",\d{2},")


def _leading_group_limit(text: str) -> Optional[int]:
    """Most digits a well-formed amount can have before its first comma.
    ``None`` for an ungrouped number (no commas), which has no limit."""
    if "," not in text:
        return None
    return 2 if _INDIAN_GROUP_RE.search(text) else 3


def _leading_digits(text: str) -> int:
    head = text.split(",", 1)[0] if "," in text else ""
    return len(head)


# A number's glyphs advance by the same step. Across the corpus, every glyph a
# wide amount extends over is within 0.5% of the amount's own step; a glyph
# stepping further from it, wider or narrower, belongs to another cell.
PITCH_TOLERANCE = 0.02


def _pen_x(c: Char) -> float:
    """Where the glyph's pen position is. Ink boxes vary with the glyph's shape
    ("1" is narrow); the pen advances by a fixed width per glyph."""
    return c.ox if c.ox is not None else c.x0


def _pitch_class(c: Char) -> str:
    return "digit" if c.text.isdigit() else "separator"


def _fits_pitch(glyph: Char, number: List[Char]) -> bool:
    """Whether ``glyph``, printed just left of ``number``, steps to it the way
    the number's own glyphs of the same kind step to their neighbours. With
    nothing to compare against, it fits."""
    kind = _pitch_class(glyph)
    steps = [_pen_x(b) - _pen_x(a) for a, b in zip(number, number[1:]) if _pitch_class(a) == kind]
    if not steps:
        return True
    pitch = statistics.median(steps)
    return abs(_pen_x(number[0]) - _pen_x(glyph) - pitch) <= pitch * PITCH_TOLERANCE


def _number_start(run: List[Char], zone_lo: float) -> int:
    """Index of the first glyph of ``run`` that belongs to the number in a
    right-aligned column whose zone starts at ``zone_lo``.

    Glyphs inside the zone always belong to it. A number wider than the zone
    (₹1 crore is "1,00,00,000.00") continues to its left while each glyph
    keeps the number's pitch and the amount stays well-formed. Digits that
    end the previous cell (a scheme name ending in "Option 12", #170) break
    the pitch, and once the leading group is full nothing further left can
    belong to the number, however tightly it is printed."""
    start = next(
        (i for i, c in enumerate(run) if (c.x0 + c.x1) / 2 >= zone_lo),
        len(run),
    )
    limit = _leading_group_limit("".join(c.text for c in run))
    while start > 0:
        candidate = "".join(c.text for c in run[start - 1 :])
        if limit is not None and _leading_digits(candidate) > limit:
            break
        if not _fits_pitch(run[start - 1], run[start:]):
            break
        start -= 1
    return start


def _opens_bracketed_number(runs: List[List[Char]], i: int, gap: float) -> bool:
    """Whether ``runs[i]`` is the "(" of a negative number, "(1,000.00)". A "("
    whose number has no ")" may belong to the previous cell instead."""
    if runs[i][0].text != "(" or i + 2 >= len(runs):
        return False
    number, close = runs[i + 1], runs[i + 2][0]
    return (
        number[0].text in NUMBER_GLYPHS
        and close.text == ")"
        and number[0].x0 - runs[i][0].x1 <= gap
        and close.x0 - number[-1].x1 <= gap
    )


def place_cells(line: Line, ranges: List[tuple[Column, float, float]]) -> dict[str, str]:
    """Bucket a line's glyphs into columns, given each column's (lo, hi)
    x-range, then render each cell's text in left-to-right order."""

    def column_at(ch: Char) -> Optional[Column]:
        x_mid = (ch.x0 + ch.x1) / 2
        for col, lo, hi in ranges:
            if lo <= x_mid < hi:
                return col
        return None

    zone_lo = {col.label: lo for col, lo, _ in ranges}
    cells: dict[str, list[Char]] = {col.label: [] for col, _, _ in ranges}
    runs = _glyph_runs(line.chars)
    gap = _word_gap(line.chars) if line.chars else 0.0
    for i, run in enumerate(runs):
        if _opens_bracketed_number(runs, i, gap):
            # Goes wherever the start of its number goes.
            number = runs[i + 1]
            col = column_at(number[-1])
            if col is not None and col.alignment == "right":
                if _number_start(number, zone_lo[col.label]) == 0:
                    cells[col.label].extend(run)
                    continue
        # A number that ends in a right-aligned column goes there, including
        # any leading digits printed left of the zone when the value is wider
        # than it (see _number_start).
        col = column_at(run[-1])
        if col is not None and col.alignment == "right":
            start = _number_start(run, zone_lo[col.label])
            cells[col.label].extend(run[start:])
            run = run[:start]
        for ch in run:
            if (col := column_at(ch)) is not None:
                cells[col.label].append(ch)
    out = {}
    for label, chars in cells.items():
        if not chars:
            continue
        chars.sort(key=lambda c: c.x0)
        gap = _word_gap(chars)
        parts, prev_x1 = [], None
        for c in chars:
            if prev_x1 is not None and (c.x0 - prev_x1) > gap:
                parts.append(" ")
            parts.append(c.text)
            prev_x1 = c.x1
        out[label] = "".join(parts).strip()
    return out
