"""CAMS/KFin DETAILED numbers wider than NUMERIC_ZONE_WIDTH (issue #161).

A bracketed ₹10 crore amount, or any ₹100 crore one, starts further left than
the 55pt numeric zone. Its leading glyphs must stay with the number, not end
up in the description, and the opening bracket must keep the amount negative.
"""

from __future__ import annotations

import ctypes
from decimal import Decimal

import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pytest

from casparser.parsers import cams_detailed
from casparser.parsers.extract import extract_pages
from casparser.types import InvestorInfo

from .test_cams_units import (  # noqa: F401 (parse_lines is a fixture)
    CHAR_W,
    L,
    R,
    _txns,
    parse_lines,
)

WIDE_AMOUNTS = [
    "10,00,00,000.00",
    "(10,00,00,000.00)",
    "1,00,00,00,000.00",
    "(1,00,00,00,000.00)",
    "10,00,00,00,000.00",
    "(10,00,00,00,000.00)",
    "(100,000,000.00)",
    "1,000,000,000.00",
]


def _value(text: str) -> Decimal:
    number = Decimal(text.strip("()").replace(",", ""))
    return -number if text.startswith("(") else number


def _row(amount: str, *, units="10.000", balance="10.000", desc=(75, "Purchase - Online")):
    return L(
        680,
        (30, "01-Jan-2024"),
        desc,
        (R(360, amount), amount),
        (R(425, units), units),
        (R(485, "100.0000"), "100.0000"),
        (R(550, balance), balance),
    )


@pytest.mark.parametrize("amount", WIDE_AMOUNTS)
def test_wide_amount_reads_whole(parse_lines, amount):  # noqa: F811
    (txn,) = _txns(parse_lines([_row(amount)]))
    assert txn.amount == _value(amount)
    assert txn.description == "Purchase - Online"
    assert (txn.units, txn.nav, txn.balance) == (Decimal("10"), Decimal("100"), Decimal("10"))


def test_wide_units_read_whole(parse_lines):  # noqa: F811
    units = "(10,00,00,000.000)"
    (txn,) = _txns(parse_lines([_row("(500.00)", units=units)]))
    assert txn.units == _value(units)
    assert txn.amount == Decimal("-500.00")


@pytest.mark.parametrize("tail", ["Instalment 12", "Purchase - BSE -", "Switch In ("])
@pytest.mark.parametrize("amount", ["1,00,00,00,000.00", "10,00,00,00,000.00"])
def test_description_beside_a_wide_amount_stays_whole(parse_lines, tail, amount):  # noqa: F811
    # The description ends 2pt, less than a word gap, before the amount.
    end = R(360, amount) - 2.0
    spaces = tail.count(" ")
    x0 = end - CHAR_W * (len(tail) + spaces)  # a space advances the pen twice
    (txn,) = _txns(parse_lines([_row(amount, desc=(x0, tail))]))
    assert txn.description == tail
    assert txn.amount == _value(amount)


# --- a statement read back from a real PDF, so glyph boxes are pdfium's

RIGHT = {"amount": 340, "units": 410, "price": 475, "balance": 550}


def _statement_pdf(path, amounts: list[str]) -> None:
    """A one-scheme DETAILED statement in Helvetica 7.5pt, one row per amount."""
    doc = raw.FPDF_CreateNewDocument()
    page = raw.FPDFPage_New(doc, 0, 595, 842)

    def put(y, x, text, *, right=False):
        obj = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", ctypes.c_float(7.5))
        buf = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
        raw.FPDFText_SetText(obj, ctypes.cast(buf, ctypes.POINTER(raw.FPDF_WCHAR)))
        if right:
            box = [ctypes.c_float() for _ in range(4)]
            raw.FPDFPageObj_GetBounds(obj, *box)
            x -= box[2].value
        raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
        raw.FPDFPage_InsertObject(page, obj)

    put(780, 30, "01-Jan-2024 To 31-Dec-2024")
    put(765, 30, "Test Mutual Fund")
    put(750, 30, "Folio No : 12345 / 67")
    put(735, 75, "T123-Test Fund - Direct Growth - ISIN: INF123A01234 Registrar : CAMS")
    put(720, 400, "Opening Unit Balance: 0.000")
    put(700, 30, "Date")
    put(700, 75, "Transaction")
    for key, label in [("amount", "Amount"), ("units", "Units"), ("price", "Price")]:
        put(700, RIGHT[key], label, right=True)
    put(700, RIGHT["balance"], "Unit", right=True)
    put(692, RIGHT["balance"], "Balance", right=True)
    for i, amount in enumerate(amounts):
        y = 675 - 15 * i
        put(y, 30, f"{i + 1:02d}-Jan-2024")
        put(y, 75, "Purchase - Online")
        put(y, RIGHT["amount"], amount, right=True)
        put(y, RIGHT["units"], "10.000", right=True)
        put(y, RIGHT["price"], "100.0000", right=True)
        put(y, RIGHT["balance"], "10.000", right=True)
    put(500, 30, "Closing Unit Balance: 10.000 NAV on 31-Dec-2024: INR 100.0000")
    raw.FPDFPage_GenerateContent(page)
    raw.FPDF_ClosePage(page)
    pdfium.PdfDocument(doc).save(path)


def test_pdf_wide_amounts_read_whole(monkeypatch, tmp_path):
    amounts = ["1,000.00", "(1,000.00)", *WIDE_AMOUNTS]
    path = tmp_path / "detailed.pdf"
    _statement_pdf(path, amounts)
    pages = extract_pages(str(path), "")
    monkeypatch.setattr(cams_detailed, "extract_pages", lambda *a, **k: pages)
    monkeypatch.setattr(
        cams_detailed,
        "extract_cams_kfin_investor",
        lambda *a, **k: InvestorInfo(name="X", email="", address="", mobile=""),
    )
    txns = _txns(cams_detailed.parse(str(path), ""))
    assert [t.amount for t in txns] == [_value(a) for a in amounts]
    assert {t.description for t in txns} == {"Purchase - Online"}
