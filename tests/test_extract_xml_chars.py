"""PDFium character filtering for XML 1.0 compatibility (issue #150).

PDFium's text API reports a hyphen at the end of a line as U+FFFE and passes C0
control characters (e.g. U+0001, U+000B, U+000C, U+001F) straight through. All
of those are illegal in XML 1.0 and make downstream XML parsers fail with
`not well-formed (invalid token)`. The hyphen is read as "-"; the controls are
dropped.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from casparser.parsers import cams_detailed
from casparser.parsers.extract import extract_pages


def _build_pdf(content: bytes, font_dict: bytes, extra_objs: list[bytes] = ()) -> bytes:
    """Build a minimal single-page PDF using the given content stream and font."""
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(content)} >>\nstream\n".encode()
            + content
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj\n<< " + font_dict + b" >>\nendobj\n",
        *extra_objs,
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(out)


def _text_op(x: int, y: int, text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"1 0 0 1 {x} {y} Tm ({escaped}) Tj\n".encode("ascii")


def test_detailed_misc_row_keeps_line_end_hyphen(tmp_path):
    """A line-ending hyphen in a wrapped MISC row makes PDFium emit U+FFFE."""
    lines = [
        (30, 815, "Email Id: test@example.com"),
        (30, 805, "Test Investor"),
        (30, 795, "Mobile: +919999999999"),
        (30, 770, "01-Jan-2024 To 31-Dec-2024"),
        (30, 755, "Test Mutual Fund"),
        (30, 740, "Folio No : 12345 / 67"),
        (75, 725, "T123-Test Fund - Direct Growth - ISIN: INF123A01234 Registrar : CAMS"),
        (400, 710, "Opening Unit Balance: 0.000"),
        (30, 690, "Date"),
        (75, 690, "Transaction"),
        (310, 690, "Amount"),
        (385, 690, "Units"),
        (455, 690, "Price"),
        (520, 690, "Unit Balance"),
        (30, 670, "01-Jan-2024"),
        (75, 670, "***Registration of Nominee-"),
        (75, 661, "Updated***"),
        (30, 620, "Closing Unit Balance: 0.000 NAV on 31-Dec-2024: INR 100.0000"),
    ]
    content = b"BT /F1 7.5 Tf\n" + b"".join(_text_op(x, y, t) for x, y, t in lines) + b"ET\n"
    path = tmp_path / "misc_fffe.pdf"
    path.write_bytes(_build_pdf(content, b"/Type /Font /Subtype /Type1 /BaseFont /Helvetica"))

    data = cams_detailed.parse(str(path), "")
    (txn,) = data.folios[0].schemes[0].transactions
    assert "\ufffe" not in txn.description
    assert txn.description == "***Registration of Nominee- Updated***"
    # Must be accepted by an XML 1.0 parser without `not well-formed (invalid token)`.
    assert ET.fromstring(f"<d>{txn.description}</d>").text == txn.description


def test_extract_pages_drops_xml_illegal_controls_and_keeps_tab(tmp_path):
    """C0 controls other than tab are dropped; tab and printable text stay."""
    cmap = (
        b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        b"/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
        b"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        b"2 beginbfchar\n<41> <0041>\n<42> <0042>\nendbfchar\n"
        b"endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
    )
    content = b"BT /F1 10 Tf 30 700 Td <41010B0C1F0942> Tj ET\n"
    extra = [
        f"6 0 obj\n<< /Length {len(cmap)} >>\nstream\n".encode() + cmap + b"\nendstream\nendobj\n"
    ]
    path = tmp_path / "controls.pdf"
    path.write_bytes(
        _build_pdf(
            content,
            b"/Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R",
            extra,
        )
    )

    pages = extract_pages(str(path), "")
    chars = "".join(c.text for c in pages[0].lines[0].chars)
    assert chars == "A\tB"
    text = pages[0].lines[0].text
    assert ET.fromstring(f"<d>{text}</d>").text == text
