"""Unit tests for CAMS/KFin SUMMARY numeric cells wider than NUMERIC_WIDTH.

`cams_summary.parse` runs on synthetic `Line`s (extraction monkeypatched).
An amount of ₹1 crore or more ("1,00,00,000.00") starts further left than
the 42pt numeric zone; its leading digit must stay with the number, not
drop out or join the scheme name.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from casparser.parsers import cams_summary
from casparser.parsers.extract import Char, Line, Page
from casparser.types import InvestorInfo

ADV = 3.9  # glyph advance (pts); a space advances the pen by one more
CHAR_H = 5.0  # word gap = max(1.5, 0.6 × CHAR_H) = 3pt
TEXT_GAP = 0.5  # gap between glyph boxes inside a word
NUM_GAP = 2.0  # inside a number: PDFium boxes leave ~2pt around "1" or ","


def L(baseline: float, *segs: tuple[float, str, float]) -> Line:
    """A synthetic Line from (x0, text, glyph gap) segments. Spaces
    advance the pen but emit no Char."""
    chars = []
    for x0, text, gap in segs:
        for i, ch in enumerate(text):
            if ch != " ":
                x = x0 + i * ADV
                chars.append(
                    Char(text=ch, x0=x, y0=baseline, x1=x + ADV - gap, y1=baseline + CHAR_H)
                )
    return Line(page=1, baseline=baseline, chars=chars)


def left(x0: float, text: str) -> tuple[float, str, float]:
    return (x0, text, TEXT_GAP)


def right(x_hi: float, text: str, gap: float = TEXT_GAP) -> tuple[float, str, float]:
    """Right-aligned: the last glyph box ends at x_hi."""
    return (x_hi - ADV * len(text) + gap, text, gap)


def number(x_hi: float, text: str) -> tuple[float, str, float]:
    return right(x_hi, text, NUM_GAP)


# Column edges: left edges for text, right edges for numbers (CAMS layout).
COST_R, BAL_R, NAV_R, VALUE_R = 470, 540, 650, 730
HEADER = L(
    700,
    left(30, "Folio No."),
    left(92, "ISIN"),
    left(156, "Scheme Name"),
    right(COST_R, "Cost Value"),
    right(BAL_R, "Unit Balance"),
    left(556, "NAV Date"),
    right(NAV_R, "NAV"),
    right(VALUE_R, "Market Value"),
    left(748, "Registrar"),
)


def row(cost: str, value: str, *, units: str = "4,000.000", scheme=None) -> Line:
    return L(
        680,
        left(30, "91234567"),
        left(92, "INFZ90K01LQ6"),
        scheme or left(156, "FLQDG-Fictiva Liquid Fund - Direct Plan - Growth"),
        number(COST_R, cost),
        number(BAL_R, units),
        left(556, "31-Mar-2025"),
        number(NAV_R, "2,911.4521"),
        number(VALUE_R, value),
        left(748, "CAMS"),
    )


@pytest.fixture
def parse_row(monkeypatch):
    def run(line: Line):
        monkeypatch.setattr(
            cams_summary, "extract_pages", lambda *a, **k: [Page(number=1, lines=[HEADER, line])]
        )
        monkeypatch.setattr(
            cams_summary,
            "extract_cams_kfin_investor",
            lambda *a, **k: InvestorInfo(name="X", email="", address="", mobile=""),
        )
        (folio,) = cams_summary.parse("synthetic.pdf", "").folios
        (scheme,) = folio.schemes
        return scheme

    return run


@pytest.mark.parametrize("amount", ["1,00,00,000.00", "12,34,56,789.01", "1,00,00,00,000.00"])
def test_wide_cost_and_value_read_whole(parse_row, amount):
    scheme = parse_row(row(amount, amount))
    expected = Decimal(amount.replace(",", ""))
    assert scheme.valuation.cost == expected
    assert scheme.valuation.value == expected
    assert scheme.scheme == "Fictiva Liquid Fund - Direct Plan - Growth"
    assert scheme.close == Decimal("4000.000")
    assert scheme.valuation.nav == Decimal("2911.4521")


def test_wide_unit_balance_reads_whole(parse_row):
    scheme = parse_row(row("1,10,00,000.00", "1,16,45,808.40", units="12,34,567.890"))
    assert scheme.close == Decimal("1234567.890")


@pytest.mark.parametrize("space_glyph", [False, True])
def test_name_ending_in_digits_stays_apart_from_cost(parse_row, space_glyph):
    # The scheme name ends one space before a crore cost, optionally with
    # the space as a glyph whose box fills the gap.
    cost = "1,10,00,000.00"
    cost_x0 = number(COST_R, cost)[0]
    name = right(cost_x0 - ADV - TEXT_GAP, "FFT12-Fictiva Fixed Term Plan - Series 12")
    line = row(cost, "1,16,45,808.40", scheme=name)
    if space_glyph:
        line.chars.append(Char(text=" ", x0=cost_x0 - ADV, y0=680, x1=cost_x0, y1=680 + CHAR_H))
    scheme = parse_row(line)
    assert scheme.scheme == "Fictiva Fixed Term Plan - Series 12"
    assert scheme.valuation.cost == Decimal("11000000.00")


def test_letters_touching_a_number_stay_out_of_it(parse_row):
    # Only digits, "," and "." join a number: a name ending right at a
    # crore cost keeps its last word.
    cost = "1,10,00,000.00"
    name = right(
        number(COST_R, cost)[0] - TEXT_GAP, "FLQDG-Fictiva Liquid Fund - Direct Plan - Growth"
    )
    scheme = parse_row(row(cost, "1,16,45,808.40", scheme=name))
    assert scheme.scheme == "Fictiva Liquid Fund - Direct Plan - Growth"
    assert scheme.valuation.cost == Decimal("11000000.00")


@pytest.mark.parametrize("gap", [0.5, 2.0])
def test_name_digits_printed_tight_against_cost_stay_in_name(parse_row, gap):
    # #170: a scheme name ending in digits printed closer than a word gap to a
    # 10-lakh cost. The cost's leading group ("10") is already full, so "12"
    # can't be part of it and stays in the name.
    cost = "10,00,000.00"
    name = right(number(COST_R, cost)[0] - gap, "FFMP12-Fictiva Fixed Maturity Plan - Option 12")
    scheme = parse_row(row(cost, "10,00,000.00", scheme=name))
    assert scheme.scheme == "Fictiva Fixed Maturity Plan - Option 12"
    assert scheme.valuation.cost == Decimal("1000000.00")


def test_wide_western_grouped_amount_reads_whole(parse_row):
    scheme = parse_row(row("123,456,789.01", "123,456,789.01"))
    assert scheme.valuation.cost == Decimal("123456789.01")
    assert scheme.valuation.value == Decimal("123456789.01")


@pytest.mark.parametrize(
    "suffix, cost",
    [
        ("Option 12", "1,00,00,000.00"),
        ("Option 1", "1,00,00,000.00"),
        ("Option 4", "1,00,00,000.00"),
        ("Option 1", "1,234,567.00"),
    ],
)
@pytest.mark.parametrize("pen_positions", [False, True])
def test_name_digits_break_the_pitch_of_a_cost_with_room(parse_row, suffix, cost, pen_positions):
    # #170: the cost's leading group has room for another digit, so grouping
    # alone can't tell. The name's last digit is 2pt (more than a glyph's
    # spacing) from the cost, which breaks the cost's pitch.
    name = right(number(COST_R, cost)[0] - 2.0, f"FFMP12-Fictiva Fixed Maturity Plan - {suffix}")
    line = row(cost, "1,16,45,808.40", scheme=name)
    if pen_positions:  # as read from a real PDF
        for c in line.chars:
            c.ox = c.x0
    scheme = parse_row(line)
    assert scheme.scheme == f"Fictiva Fixed Maturity Plan - {suffix}"
    assert scheme.valuation.cost == Decimal(cost.replace(",", ""))


def test_wide_amount_follows_pen_positions_not_ink_boxes(parse_row):
    # Real fonts draw "1" narrower than its advance, offset right, so ink boxes
    # step unevenly through "21,00,00,000.00". The pen advances evenly, and
    # that is what decides whether a digit left of the zone is part of it.
    line = row("21,00,00,000.00", "21,00,00,000.00")
    for c in line.chars:
        c.ox = c.x0
        if c.text == "1":
            c.x0 += 0.8
    scheme = parse_row(line)
    assert scheme.valuation.cost == Decimal("210000000.00")
    assert scheme.valuation.value == Decimal("210000000.00")


# --- rows read back from a real PDF, so glyph boxes and pen positions are pdfium's


def _summary_pdf(path, name: str, cost: str, name_step: float) -> None:
    """One SUMMARY header and row in Helvetica 7pt. The name's last glyph's pen
    origin sits ``name_step`` pts left of the cost's first."""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    size, y = 7.0, 680.0
    adv = {**dict.fromkeys("0123456789", 0.556), ",": 0.278, ".": 0.278}

    def width(text):
        return sum(adv[c] for c in text) * size

    doc = raw.FPDF_CreateNewDocument()
    page = raw.FPDFPage_New(doc, 0, 842, 595)

    def put(text, x, at=y):
        obj = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", ctypes.c_float(size))
        buf = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
        raw.FPDFText_SetText(obj, ctypes.cast(buf, ctypes.POINTER(raw.FPDF_WCHAR)))
        raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, at)
        raw.FPDFPage_InsertObject(page, obj)

    for text, x in [("Folio No.", 30), ("ISIN", 92), ("Scheme Name", 156), ("NAV Date", 556)]:
        put(text, x, 700)
    for text, x_hi in [("Cost Value", 470), ("Unit Balance", 540), ("NAV", 650)]:
        put(text, x_hi - 3.3 * len(text), 700)
    put("Market Value", 730 - 3.3 * 12, 700)
    put("Registrar", 748, 700)
    cost_x0 = 470 - width(cost)
    # Helvetica advances for the name's letters aren't tabulated here, so the
    # name ends in digits and is placed by its digits' advances from the right.
    head, digits = name.rstrip("0123456789"), name[len(name.rstrip("0123456789")) :]
    digits_x0 = cost_x0 - name_step - width(digits[:-1])
    put(digits, digits_x0)
    head = head.rstrip()
    put(head, digits_x0 - 3.0 - 3.3 * len(head))  # a space before the digits
    put("91234567", 30)
    put("INFZ90K01FC8", 92)
    for text, x_hi in [(cost, 470), ("10,000.000", 540), ("100.0000", 650), ("10,00,000.00", 730)]:
        put(text, x_hi - width(text))
    put("31-Mar-2026", 556)
    put("CAMS", 748)
    raw.FPDFPage_GenerateContent(page)
    raw.FPDF_ClosePage(page)
    pdfium.PdfDocument(doc).save(path)


@pytest.fixture
def parse_pdf_row(monkeypatch, tmp_path):
    from casparser.parsers.extract import extract_pages

    def run(name: str, cost: str, name_step: float):
        path = tmp_path / "summary.pdf"
        _summary_pdf(path, name, cost, name_step)
        pages = extract_pages(str(path), "")
        monkeypatch.setattr(cams_summary, "extract_pages", lambda *a, **k: pages)
        monkeypatch.setattr(
            cams_summary,
            "extract_cams_kfin_investor",
            lambda *a, **k: InvestorInfo(name="X", email="", address="", mobile=""),
        )
        (folio,) = cams_summary.parse(str(path), "").folios
        (scheme,) = folio.schemes
        return scheme

    return run


@pytest.mark.parametrize(
    "name_step",
    [
        3.56,  # narrower than the cost's 3.89pt digit pitch (#170)
        3.89 + 0.1,  # 0.1pt wider
        3.89 + 0.8,
    ],
)
def test_pdf_name_digit_off_the_cost_pitch_stays_in_name(parse_pdf_row, name_step):
    scheme = parse_pdf_row(
        "FFMP12-Fictiva Fixed Maturity Plan - Option 4", "1,00,00,000.00", name_step
    )
    assert scheme.scheme == "Fictiva Fixed Maturity Plan - Option 4"
    assert scheme.valuation.cost == Decimal("10000000.00")


@pytest.mark.parametrize("cost", ["1,00,00,000.00", "21,00,00,000.00", "123,456,789.01"])
def test_pdf_wide_cost_reads_whole(parse_pdf_row, cost):
    scheme = parse_pdf_row("FFMP12-Fictiva Fixed Maturity Plan - Option 4", cost, 3.89 + 3.0)
    assert scheme.valuation.cost == Decimal(cost.replace(",", ""))
