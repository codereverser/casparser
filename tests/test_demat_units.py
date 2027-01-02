"""Unit tests for NSDL/CDSL parser helpers — exercise the corner-case
branches that the end-to-end NSDL+CDSL fixtures don't hit (decimal
parsing edge cases, joint-name owner block, summary-table row
recognisers, MF holdings row anomaly handling, etc.)."""

from __future__ import annotations

from decimal import Decimal

import pytest

import casparser.parsers.cdsl as cdsl_p
import casparser.parsers.nsdl as nsdl_p
import casparser.parsers.pageobj as pageobj_p
from casparser.exceptions import CASParseError
from casparser.parsers._investor import extract_nsdl_cdsl_investor
from casparser.parsers.pageobj import (
    SOFT_HYPHEN,
    Atom,
    Block,
    Cell,
    _cells_from_block_atoms,
    _join_column_atoms,
    blocks_from_atoms,
)
from casparser.types import InvestorInfo


def _cell(
    text: str, x_left: float = 0.0, x_right: float = 10.0, y_top: float = 0.0, y_bot: float = 0.0
) -> Cell:
    """Construct a `Cell` with one synthetic atom backing it."""
    a = Atom(x_left, x_right, y_top, y_bot, text, "Helvetica", stream_seq=0)
    return Cell(
        x_left=x_left,
        x_right=x_right,
        y_top=y_top,
        y_bot=y_bot,
        text=text,
        atoms=[a],
    )


def _block(*cells: Cell, page: int = 8) -> Block:
    return Block(page=page, cells=list(cells))


# ---------------------------------------------------------------- decimals


class TestDecimalHelpers:
    """Exercises NSDL + CDSL `_to_decimal` / `_opt_decimal` edge cases.
    Both modules carry a copy of the helpers; we test both to make sure
    the branches in each file are hit."""

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    def test_to_decimal_handles_none(self, mod):
        assert mod._to_decimal(None) == Decimal(0)

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    @pytest.mark.parametrize("placeholder", ["", " ", "-", "--", "N.A", "NA"])
    def test_to_decimal_handles_placeholders(self, mod, placeholder):
        assert mod._to_decimal(placeholder) == Decimal(0)

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    def test_to_decimal_strips_commas(self, mod):
        assert mod._to_decimal("1,23,456.78") == Decimal("123456.78")

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    def test_to_decimal_swallows_invalid(self, mod):
        # An unparseable string falls back to 0 rather than raising.
        assert mod._to_decimal("not a number") == Decimal(0)

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    def test_opt_decimal_returns_none_on_placeholders(self, mod):
        assert mod._opt_decimal(None) is None
        assert mod._opt_decimal("--") is None
        assert mod._opt_decimal("") is None
        assert mod._opt_decimal("garbage!") is None

    @pytest.mark.parametrize("mod", [nsdl_p, cdsl_p])
    def test_opt_decimal_parses_value(self, mod):
        assert mod._opt_decimal("1,234.5") == Decimal("1234.5")


# ---------------------------------------------------------------- CDSL


class TestCDSLHelpers:
    def test_split_bo_id_cdsl(self):
        # All-digit BO ID → CDSL; first 8 = DP, last 8 = client.
        assert cdsl_p._split_bo_id("1111222233334444") == (
            "CDSL",
            "11112222",
            "33334444",
        )

    def test_split_bo_id_nsdl(self):
        # NSDL DP IDs start with `IN`.
        assert cdsl_p._split_bo_id("IN12345699998888") == (
            "NSDL",
            "IN123456",
            "99998888",
        )

    def test_split_bo_id_invalid_length(self):
        assert cdsl_p._split_bo_id("12345") == ("", "", "")

    def test_split_bo_id_unrecognised(self):
        # Doesn't start with IN and isn't all digits → can't classify.
        assert cdsl_p._split_bo_id("ABCD123412341234") == ("", "", "")

    @pytest.mark.parametrize(
        "header, bo_id",
        [
            ("DP Name : EXAMPLE BROKER LIMITED BO ID : 1111222233334444", "1111222233334444"),
            ("DP Name : EXAMPLE BROKER LIMITED DPID : IN12345699998888", "IN12345699998888"),
            # Labels repeated in Hindi and Tamil (#162), including stacked block cells.
            (
                "DP Name : DP का नाम: DP பெயர் : EXAMPLE BROKER LIMITED EXAMPLE BROKER LIMITED"
                " BO ID : BO ID: BO ஐடி : 1111222233334444",
                "1111222233334444",
            ),
            (
                "DP Name :\t\tDP\t\tका नाम:\t\tDP\t\tபெயர் :\t\tEXAMPLE BROKER LIMITED"
                "\t\tBO ID :\t\tBO ID:\t\tBO\t\tஐடி :\t\t1111222233334444",
                "1111222233334444",
            ),
            (
                "DP Name :\nDP\t\tபெயர் :\nका नाम:\t\tEXAMPLE BROKER LIMITED"
                "\t\tBO ID :\t\tBO ID:\t\tஐடி :\t\t1111222233334444",
                "1111222233334444",
            ),
            # Apply the same matching rule to other scripts and DPID headers.
            (
                "DP Name : EXAMPLE BROKER LIMITED BO ID : BO ID: BO ডিম্যাট\u00a0আইডি :"
                " 1111222233334444",
                "1111222233334444",
            ),
            (
                "DP Name : EXAMPLE BROKER LIMITED DPID : DPID: DPID ஐடி : IN12345699998888",
                "IN12345699998888",
            ),
            # Skip the placeholder and reference by finding the later explicit label.
            (
                "DP Name : EXAMPLE BROKER LIMITED\t\tBO ID : -\t\tReference : 2222333344445555"
                "\t\tBO ID : 1111222233334444",
                "1111222233334444",
            ),
            # Unicode whitespace alone cannot supply a label.
            (
                "DP Name : EXAMPLE BROKER LIMITED BO ID :\u00a0: 2222333344445555"
                " BO ID : 1111222233334444",
                "1111222233334444",
            ),
        ],
        ids=[
            "cdsl",
            "nsdl",
            "regional-line",
            "regional-cells",
            "regional-stacked",
            "other-script",
            "nsdl-regional",
            "later-bo-id",
            "blank-regional-label",
        ],
    )
    def test_section_boid_header(self, header, bo_id):
        m = cdsl_p.SECTION_BOID_RE.search(header)
        assert m is not None
        assert m.group(2) == bo_id

    def test_account_key_normalises(self):
        assert cdsl_p._account_key("cdsl", " 11112222 ", "33334444 ") == (
            "CDSL",
            "11112222",
            "33334444",
        )

    def test_full_type_format(self):
        assert cdsl_p._full_type("cdsl") == "CDSL Demat Account"

    def test_looks_numeric(self):
        assert cdsl_p._looks_numeric("1,234.5")
        assert cdsl_p._looks_numeric("-100")
        assert not cdsl_p._looks_numeric("ARN-0005")
        assert not cdsl_p._looks_numeric("DIRECT")
        assert not cdsl_p._looks_numeric("")

    def test_looks_numeric_leading_dot(self):
        """CDSL drops the leading zero on small fractional balances
        (`0.196` -> `.196`); the classifier must still treat them as
        numeric, otherwise the cell mis-buckets and the row layout
        shifts silently."""
        assert cdsl_p._looks_numeric(".196")
        assert cdsl_p._looks_numeric(".69")
        assert cdsl_p._looks_numeric("-.5")
        assert cdsl_p._looks_numeric("0.196")
        # naked separators must still fail
        assert not cdsl_p._looks_numeric(".")
        assert not cdsl_p._looks_numeric("-")

    def test_is_total_row(self):
        block = _block(_cell("Sub Total"), _cell("100.00"))
        assert cdsl_p._is_total_row(block)
        block2 = _block(_cell("INE000A01001"), _cell("100"))
        assert not cdsl_p._is_total_row(block2)

    def test_is_holdings_header(self):
        # A column-header row mentioning ISIN + Security keywords but
        # NOT carrying an actual ISIN value.
        block = _block(
            _cell("ISIN"),
            _cell("Security"),
            _cell("Current Bal"),
            _cell("Market Price"),
        )
        assert cdsl_p._is_holdings_header(block)
        # A data row IS NOT a header.
        data_row = _block(_cell("INE000A01001"), _cell("EXAMPLE COMPANY LIMITED"))
        assert not cdsl_p._is_holdings_header(data_row)

    def test_parse_holdings_row_rejects_no_isin(self):
        block = _block(_cell("Not an ISIN"), _cell("name"), _cell("100"))
        assert cdsl_p._parse_holdings_row(block) is None

    def test_parse_holdings_row_skips_at_marker(self):
        """The leading `@` marker (suspended issue) sits between ISIN
        and name and should be skipped."""
        block = _block(
            _cell("INE000A01001", 20, 60),
            _cell("@", 80, 85),
            _cell("EXAMPLE COMPANY LIMITED", 90, 200),
            _cell("100", 240, 270),
            _cell("--", 300, 320),
            _cell("--", 340, 360),
            _cell("--", 380, 400),
            _cell("100", 440, 460),
            _cell("450.50", 500, 540),
            _cell("45050.00", 560, 620),
        )
        row = cdsl_p._parse_holdings_row(block)
        assert row is not None
        isin, name, shares, price, value = row
        assert isin == "INE000A01001"
        assert name == "EXAMPLE COMPANY LIMITED"
        assert shares == Decimal("100")
        assert price == Decimal("450.50")
        assert value == Decimal("45050.00")

    def test_parse_holdings_row_all_dashes(self):
        """Rights-entitlement rows with all-`--` balances should still
        parse — the `data_start` finder accepts `--` as the first data
        cell."""
        block = _block(
            _cell("INE000A01002", 20, 60),
            _cell("EXAMPLE RIGHTS ENTITL", 80, 200),
            _cell("--", 240, 260),
            _cell("--", 300, 320),
            _cell("--", 340, 360),
            _cell("--", 380, 400),
            _cell("--", 440, 460),
            _cell("6.29", 500, 540),
            _cell("0.00", 560, 620),
        )
        row = cdsl_p._parse_holdings_row(block)
        assert row is not None
        _, _, shares, price, value = row
        assert shares == Decimal(0)
        assert price == Decimal("6.29")
        assert value == Decimal(0)

    def test_parse_holdings_row_returns_none_on_short_block(self):
        block = _block(_cell("INE000A01001"), _cell("name"), _cell("100"))
        # Only 3 cells — fewer than the 3 trailing data cells required.
        assert cdsl_p._parse_holdings_row(block) is None

    def test_mf_holdings_full_row_with_invested_and_value(self):
        """13-cell template (distribution mode + invested + value):
        units | NAV | invested | value get assigned positionally."""
        block = _block(
            _cell("EXFND - Example Fund", 22, 90),
            _cell("INF000A01001", 192, 230),
            _cell("12345", 273, 300),
            _cell("ARN-1234", 320, 360),  # distribution mode (non-numeric)
            _cell("100.000", 380, 410),  # units
            _cell("25.0000", 430, 460),  # NAV
            _cell("2000.00", 480, 510),  # invested
            _cell("2500.00", 530, 560),  # value
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.balance == Decimal("100.000")
        assert mf.nav == Decimal("25.0000")
        assert mf.total_cost == Decimal("2000.00")
        assert mf.value == Decimal("2500.00")

    def test_mf_holdings_reduced_row_distrib_no_invested(self):
        """Reduced template: distribution-mode column present but NO
        separate 'invested' column (units | NAV | value). The third
        numeric is the current value, not the cost — regression for a
        row that previously parsed value=0."""
        block = _block(
            _cell("EXFND - Example Fund", 22, 90),
            _cell("INF000A01001", 192, 230),
            _cell("12345", 273, 300),
            _cell("DIR", 320, 360),  # distribution mode (non-numeric)
            _cell("100.000", 380, 410),  # units
            _cell("25.0000", 430, 460),  # NAV
            _cell("2500.00", 530, 560),  # value (no invested column)
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.balance == Decimal("100.000")
        assert mf.nav == Decimal("25.0000")
        assert mf.value == Decimal("2500.00")  # not 0
        assert mf.total_cost is None

    def test_mf_holdings_wrapped_folio(self):
        """A long folio wraps its `<digits>/<digits>` tail into the next
        cell ("910121125" | "82/0"). It must be spliced back into the
        full folio (91012112582/0), not truncated to its head — and the
        tail must not be mistaken for the distribution-mode column, which
        would shift the numerics. Regression for dropped folio tails."""
        block = _block(
            _cell("SPGD - Motilal Oswal S&P 500 Index Fund", 22, 120),
            _cell("INF247L01AG2", 192, 230),
            _cell("910121125", 273, 300),  # folio head
            _cell("82/0", 305, 325),  # folio tail (wrapped onto next cell)
            _cell("DIRECT", 340, 380),  # distribution mode
            _cell("20037.345", 400, 430),  # units
            _cell("28.3293", 450, 480),  # NAV
            _cell("250504.20", 500, 530),  # invested
            _cell("567643.96", 550, 580),  # value
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        # Full folio reconstructed (no dash, matching the authoritative
        # "Folio No :" block), not truncated to "910121125".
        assert mf.folio == "91012112582/0"
        # Numerics still align after the tail cell is consumed by folio.
        assert mf.balance == Decimal("20037.345")
        assert mf.nav == Decimal("28.3293")
        assert mf.total_cost == Decimal("250504.20")
        assert mf.value == Decimal("567643.96")
        # value is consistent with balance * nav
        assert abs(mf.balance * mf.nav - mf.value) <= Decimal("0.01")

    def test_mf_holdings_pnl_identity_full_row(self):
        """Full distrib row: profit and return% at the tail."""
        block = _block(
            _cell("EXFND - Example Fund", 22, 90),
            _cell("INF000A01001", 192, 230),
            _cell("12345", 273, 300),
            _cell("DIRECT", 320, 360),
            _cell("100.000", 380, 410),
            _cell("25.0000", 430, 460),
            _cell("2000.00", 480, 510),
            _cell("2500.00", 530, 560),
            _cell("0.10", 570, 590),
            _cell("0", 600, 620),
            _cell("500.00", 630, 650),
            _cell("25.00", 660, 680),
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.pnl == Decimal("500.00")
        assert mf.return_ == Decimal("25.00")

    def test_mf_holdings_return_only_tail(self):
        """1684130326 geometry: no printed profit; return% must not land in pnl."""
        block = _block(
            _cell("32Z - Aditya Birla Sun Life Corporate Bond Fund - ", 21.5, 90),
            _cell("INF209K01S38", 112.3, 230),
            _cell("1040936382", 167.2, 300),
            _cell("DIRECT", 219.0, 360),
            _cell("ARN-", 222.8, 380),
            _cell("11.343", 269.4, 410),
            _cell("95.6053", 299.6, 460),
            _cell("1,000.00", 348.1, 510),
            _cell("1,084.45", 398.1, 560),
            _cell("0", 469.1, 590),
            _cell(".31", 507.9, 620),
            _cell("0", 574.1, 650),
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.value == Decimal("1084.45")
        assert mf.total_cost == Decimal("1000.00")
        assert mf.pnl is None
        assert mf.return_ == Decimal("0.31")


# ---------------------------------------------------------------- NSDL


class TestNSDLHelpers:
    def test_full_type_format(self):
        assert nsdl_p._full_type("cdsl") == "CDSL Demat Account"
        assert nsdl_p._full_type("nsdl") == "NSDL Demat Account"

    def test_account_key_normalises(self):
        assert nsdl_p._account_key("nsdl", " IN301151 ", " 12241815 ") == (
            "NSDL",
            "IN301151",
            "12241815",
        )

    def test_is_total_row(self):
        assert nsdl_p._is_total_row(_block(_cell("Sub Total"), _cell("100")))
        assert nsdl_p._is_total_row(_block(_cell("Grand Total"), _cell("1,00,000")))
        assert not nsdl_p._is_total_row(_block(_cell("INE000A01001")))

    def test_section_marker_kind(self):
        assert nsdl_p._section_marker_kind(_block(_cell("Equity Shares"))) == "equities"
        assert nsdl_p._section_marker_kind(_block(_cell("Mutual Funds (M)"))) == "mfunds"
        assert nsdl_p._section_marker_kind(_block(_cell("Corporate Bonds (C)"))) == "bonds"
        assert nsdl_p._section_marker_kind(_block(_cell("Sovereign Gold Bonds (SGB)"))) == "bonds"
        # Unsupported markers are still recognised so we don't misroute
        # the next data row into the previous section.
        assert nsdl_p._section_marker_kind(_block(_cell("Preference Shares (P)"))) == "unsupported"
        # A multi-cell row is not a marker.
        assert (
            nsdl_p._section_marker_kind(_block(_cell("Equity Shares"), _cell("A"), _cell("B")))
            is None
        )
        # An unknown short label is not a marker.
        assert nsdl_p._section_marker_kind(_block(_cell("Random Caption"))) is None

    def test_detect_mode_from_header(self):
        # MF Holdings table
        mfh = _block(
            _cell("ISIN"),
            _cell("ISIN Description"),
            _cell("Folio No."),
            _cell("No. of Units"),
            _cell("Average"),
            _cell("Total Cost"),
        )
        assert nsdl_p._detect_mode_from_header(mfh) == "mf_holdings"
        # Detailed equity table without a section hint -> equities_detailed.
        eq_det = _block(
            _cell("ISIN"),
            _cell("Security"),
            _cell("Current Bal"),
            _cell("Market Price"),
            _cell("Value in"),
        )
        assert nsdl_p._detect_mode_from_header(eq_det) == "equities_detailed"
        # ... but the same header in a 'bonds' context routes to bonds_detailed,
        # and in an 'mfunds' context to mfunds_detailed.
        assert nsdl_p._detect_mode_from_header(eq_det, "bonds") == "bonds_detailed"
        assert nsdl_p._detect_mode_from_header(eq_det, "mfunds") == "mfunds_detailed"
        # Summary bonds table.
        bd_sum = _block(
            _cell("ISIN"),
            _cell("Company Name"),
            _cell("Coupon Rate"),
            _cell("Frequency"),
            _cell("Maturity Date"),
            _cell("Face Value"),
        )
        assert nsdl_p._detect_mode_from_header(bd_sum) == "bonds_summary"
        # Summary equity table
        eq_sum = _block(
            _cell("Stock Symbol"),
            _cell("ISIN"),
            _cell("Company Name"),
        )
        assert nsdl_p._detect_mode_from_header(eq_sum) == "equities_summary"
        # Summary MF table
        mf_sum = _block(
            _cell("ISIN"),
            _cell("ISIN Description"),
            _cell("NAV"),
        )
        assert nsdl_p._detect_mode_from_header(mf_sum) == "mfunds_summary"
        # A data row (carrying a real ISIN) is NOT a header.
        data_row = _block(_cell("INE000A01001"), _cell("Some Stock"))
        assert nsdl_p._detect_mode_from_header(data_row) is None
        # A truly unrecognised row returns None.
        unknown = _block(_cell("Foo"), _cell("Bar"))
        assert nsdl_p._detect_mode_from_header(unknown) is None

    def test_is_table_header(self):
        # Multiple header keywords + no ISIN → header.
        hdr = _block(
            _cell("ISIN Description    No. of\nUnits    Stock Symbol    Market Price    Value in")
        )
        assert nsdl_p._is_table_header(hdr)
        # Carrying an ISIN → data row, not header.
        data_row = _block(_cell("INE000A01001 some stock"))
        assert not nsdl_p._is_table_header(data_row)

    def test_parse_equity_row_summary_format(self):
        """Summary equity row: ISIN, name, face_value, num_shares,
        price, value. We take the last three numerics."""
        block = _block(
            _cell("INE000A01001\nEXAMPLECO.NSE"),
            _cell("EXAMPLE COMPANY LIMITED"),
            _cell("1.00"),  # face value
            _cell("100"),  # num_shares
            _cell("450.50"),  # price
            _cell("45,050.00"),  # value
        )
        eq = nsdl_p._parse_equity_row(block, detailed=False)
        assert eq is not None
        assert eq.isin == "INE000A01001"
        assert eq.num_shares == Decimal("100")
        assert eq.price == Decimal("450.50")
        assert eq.value == Decimal("45050.00")

    def test_parse_equity_row_detailed_format(self):
        """Detailed equity row: 11 numerics; num_shares = first."""
        block = _block(
            _cell("INE000A01001"),
            _cell("EXAMPLE COMPANY LIMITED"),
            _cell("100"),  # current_bal = num_shares
            _cell("100"),  # free_bal
            _cell("0"),
            _cell("0"),
            _cell("0"),
            _cell("0"),
            _cell("0"),
            _cell("0"),
            _cell("0"),
            _cell("450.50"),  # market_price
            _cell("45,050.00"),  # value
        )
        eq = nsdl_p._parse_equity_row(block, detailed=True)
        assert eq is not None
        assert eq.num_shares == Decimal("100")
        assert eq.price == Decimal("450.50")
        assert eq.value == Decimal("45050.00")

    def test_parse_equity_row_pledged_picks_closing_shares(self):
        """Pledged equity rows print a sub-amount and duplicate share counts
        before price/value — pick the count that closes shares*price~=value."""
        block = _block(
            _cell("INE552Z01027\nABDL.NSE"),
            _cell("ALLIED BLENDERS AND DISTILLERS LIMITED"),
            _cell("2.00"),  # pledged sub-amount
            _cell("300"),
            _cell("300"),
            _cell("558.30"),
            _cell("1,67,490.00"),
        )
        eq = nsdl_p._parse_equity_row(block, detailed=False)
        assert eq is not None
        assert eq.num_shares == Decimal("300")
        assert eq.price == Decimal("558.30")
        assert eq.value == Decimal("167490.00")

    def test_parse_equity_row_rejects_no_isin(self):
        block = _block(_cell("not-an-isin"), _cell("name"), _cell("1"), _cell("2"), _cell("3"))
        assert nsdl_p._parse_equity_row(block) is None

    def test_parse_equity_row_rejects_too_few_numerics(self):
        block = _block(_cell("INE000A01001"), _cell("name"), _cell("1"), _cell("2"))
        assert nsdl_p._parse_equity_row(block) is None

    def test_parse_summary_mf_row(self):
        block = _block(
            _cell("INF000A01002"),
            _cell("NIPPON INDIA ETF LIQUID BeES"),
            _cell("100.001"),  # units
            _cell("1000.00"),  # NAV
            _cell("100,000.00"),  # value
        )
        mf = nsdl_p._parse_summary_mf_row(block)
        assert mf is not None
        assert mf.isin == "INF000A01002"
        assert mf.balance == Decimal("100.001")
        assert mf.value == Decimal("100000.00")

    def test_parse_summary_mf_row_rejects_non_isin(self):
        block = _block(_cell("not-an-isin"), _cell("name"))
        assert nsdl_p._parse_summary_mf_row(block) is None

    def test_parse_summary_mf_row_pledged_picks_closing_balance(self):
        """A pledged holding prints two unit numerics — the total balance
        and the 'of which pledged' sub-amount — before NAV and value, in no
        fixed order. The parser must pick the balance that closes
        ``balance * nav ~= value``, not the leading numeric. Mirrors the
        AXIS MULTICAP pledged row that used to read balance=5,628 (the
        pledged sub-amount) instead of 7,589.734 (the total)."""
        block = _block(
            _cell("INF846K016E3"),
            _cell("AXIS MULTICAP FUND-REGULAR PLAN GROWTH"),
            _cell("5,628.000"),  # 'of which pledged' sub-amount (leads)
            _cell("7,589.734"),  # actual total balance
            _cell("18.20"),  # NAV
            _cell("1,38,133.15"),  # value (7,589.734 * 18.20)
        )
        mf = nsdl_p._parse_summary_mf_row(block)
        assert mf is not None
        assert mf.balance == Decimal("7589.734")
        assert mf.nav == Decimal("18.20")
        assert mf.value == Decimal("138133.15")

    def test_pick_balance_closing(self):
        nav, value = Decimal("18.20"), Decimal("138133.15")
        # Picks the candidate that closes balance * nav ~= value.
        assert nsdl_p._pick_balance_closing(
            [Decimal("5628.000"), Decimal("7589.734")], nav, value
        ) == Decimal("7589.734")
        # Single candidate is returned as-is.
        assert nsdl_p._pick_balance_closing([Decimal("100.001")], nav, value) == Decimal("100.001")
        # No candidate closes -> largest positive fallback.
        assert nsdl_p._pick_balance_closing(
            [Decimal("10"), Decimal("20")], Decimal("0"), Decimal("0")
        ) == Decimal("20")
        # Empty -> zero.
        assert nsdl_p._pick_balance_closing([], nav, value) == Decimal(0)

    def test_parse_mf_holdings_row_with_misplaced_ucc(self):
        """The NSDL MF Holdings table sometimes renders the UCC as a
        lone digit (`8`) at the units column's x-position. The parser
        should fold that into the UCC field rather than the numerics."""
        block = _block(
            _cell("INF000A01003\nNOT AVAILABLE", 20.0, 75.0),
            _cell("ICICI Prudential\nCorporate Bond", 80.0, 145.0),
            _cell("26777337", 167.0, 198.0),
            _cell("89,935.20", 204.0, 235.0),
            _cell("8", 231.9, 235.2),  # misplaced UCC
            _cell("27.7978", 280.0, 305.0),
            _cell("25,00,000.00", 320.0, 360.0),
            _cell("29.3146", 393.0, 418.0),
            _cell("26,36,414.65", 433.0, 473.0),
            _cell("1,36,414.65", 486.0, 522.0),
            _cell("8.61", 561.0, 574.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.isin == "INF000A01003"
        assert mf.folio == "26777337"
        assert mf.balance == Decimal("89935.20")
        assert mf.ucc == "8"
        assert mf.nav == Decimal("29.3146")
        assert mf.value == Decimal("2636414.65")
        assert mf.pnl == Decimal("136414.65")
        assert mf.return_ == Decimal("8.61")

    def test_parse_mf_holdings_row_right_shifted_layout(self):
        """Same row as the misplaced-UCC fixture, shifted ~33px right
        (nav≈426, value≈484, pnl≈555) — the trigger-statement geometry."""
        block = _block(
            _cell("INF000A01003\nNOT AVAILABLE", 20.0, 75.0),
            _cell("ICICI Prudential\nCorporate Bond", 80.0, 145.0),
            _cell("26777337", 167.0, 198.0),
            _cell("89,935.20", 204.0, 235.0),
            _cell("8", 231.9, 235.2),
            _cell("27.7978", 313.0, 338.0),
            _cell("25,00,000.00", 353.0, 393.0),
            _cell("29.3146", 426.0, 451.0),
            _cell("26,36,414.65", 484.0, 524.0),
            _cell("1,36,414.65", 555.0, 591.0),
            _cell("8.61", 630.0, 643.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.nav == Decimal("29.3146")
        assert mf.value == Decimal("2636414.65")
        assert mf.pnl == Decimal("136414.65")
        assert mf.return_ == Decimal("8.61")

    def test_parse_mf_holdings_row_reduced_columns(self):
        """Row with no avg/total cost — only units, nav, value."""
        block = _block(
            _cell("INF000A01004", 20.0, 75.0),
            _cell("Liquid Fund", 80.0, 145.0),
            _cell("12345678", 167.0, 198.0),
            _cell("100.001", 204.0, 235.0),
            _cell("1000.00", 393.0, 418.0),
            _cell("100,000.00", 433.0, 473.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.balance == Decimal("100.001")
        assert mf.nav == Decimal("1000.00")
        assert mf.value == Decimal("100000.00")
        assert mf.avg_cost is None
        assert mf.total_cost is None
        assert mf.pnl is None
        assert mf.return_ is None

    def test_parse_mf_holdings_row_pnl_without_returns(self):
        """Live INF2JJD01169 shape: tail ends with pnl only, no returns %."""
        block = _block(
            _cell("INF2JJD01169", 20.0, 75.0),
            _cell("Some Scheme", 80.0, 145.0),
            _cell("6653121493", 167.0, 198.0),
            _cell("194.410", 204.0, 235.0),
            _cell("10.2875", 280.0, 305.0),
            _cell("2000", 320.0, 360.0),
            _cell("10.2280", 393.0, 418.0),
            _cell("1988.43", 433.0, 473.0),
            _cell("-11.57", 486.0, 522.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.nav == Decimal("10.2280")
        assert mf.value == Decimal("1988.43")
        assert mf.total_cost == Decimal("2000")
        assert mf.pnl == Decimal("-11.57")
        assert mf.return_ is None

    def test_parse_mf_holdings_row_near_par_value(self):
        """Near-par market value (0.58% below cost) must not be dropped."""
        block = _block(
            _cell("INF2JJD01169", 20.0, 75.0),
            _cell("Near Par Fund", 80.0, 145.0),
            _cell("6653121493", 167.0, 198.0),
            _cell("194.410", 204.0, 235.0),
            _cell("10.2875", 280.0, 305.0),
            _cell("2000", 320.0, 360.0),
            _cell("10.2280", 393.0, 418.0),
            _cell("1988.43", 433.0, 473.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.value == Decimal("1988.43")
        assert mf.total_cost == Decimal("2000")

    def test_parse_mf_holdings_row_inf090i01wx1_near_par(self):
        """Real 1782131089 geometry: near-par value must not trigger secondary."""
        block = _block(
            _cell("INF090I01WX1\nFIMCFGP", 20.6, 75.0),
            _cell("Franklin India Multi\nCap Fund - Growth", 82.3, 145.0),
            _cell("34463878", 165.3, 198.0),
            _cell("999.950", 236.3, 235.0),
            _cell("10.0005", 298.9, 305.0),
            _cell("10,000.00", 361.1, 360.0),
            _cell("10.2603", 426.2, 451.0),
            _cell("10,259.79", 482.5, 524.0),
            _cell("259.79", 553.8, 574.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.balance == Decimal("999.950")
        assert mf.nav == Decimal("10.2603")
        assert mf.value == Decimal("10259.79")
        assert mf.total_cost == Decimal("10000.00")
        assert mf.pnl == Decimal("259.79")
        assert mf.return_ is None

    def test_parse_mf_holdings_row_inf179k01cr2(self):
        """Real 1782131089 geometry: lakh-style value fragment must not become value."""
        block = _block(
            _cell("INF179K01CR2\nMFHDFC0078", 20.5, 75.0),
            _cell("HDFC Mid Cap\nFund - Regular Plan\n- Growth", 82.2, 145.0),
            _cell("31627597", 165.3, 198.0),
            _cell("300.762", 236.3, 235.0),
            _cell("199.4933", 297.0, 305.0),
            _cell("60,000.00", 360.6, 360.0),
            _cell("199.8970", 424.3, 451.0),
            _cell("60,121.42", 482.0, 524.0),
            _cell("121.42", 554.4, 574.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.nav == Decimal("199.8970")
        assert mf.value == Decimal("60121.42")
        assert mf.pnl == Decimal("121.42")

    def test_parse_mf_holdings_row_inf194kb1aj8_small_balance(self):
        """Real 1782131089 geometry: spurious (avg,tc) pair left of true nav/value."""
        block = _block(
            _cell("INF194KB1AJ8\nNOT AVAILABLE", 20.5, 75.0),
            _cell("Bandhan Small Cap\nFund-Regular Plan Growth", 82.3, 145.0),
            _cell("8841793", 167.2, 198.0),
            _cell("62.931", 240.1, 235.0),
            _cell("47.6713", 298.3, 305.0),
            _cell("3,000.00", 362.6, 360.0),
            _cell("47.9400", 425.6, 451.0),
            _cell("3,016.91", 484.0, 524.0),
            _cell("16.91", 558.3, 574.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.balance == Decimal("62.931")
        assert mf.nav == Decimal("47.9400")
        assert mf.value == Decimal("3016.91")
        assert mf.pnl == Decimal("16.91")

    def test_parse_mf_holdings_row_lakh_value_fragment(self):
        """Full lakh value plus truncated fragment — picker keeps the full amount."""
        block = _block(
            _cell("INF740KA1RB9", 20.0, 75.0),
            _cell("Lakh Fragment Fund", 80.0, 145.0),
            _cell("12345678", 167.0, 198.0),
            _cell("13,619.00", 204.0, 235.0),
            _cell("100.00", 280.0, 305.0),
            _cell("13,619.00", 320.0, 360.0),
            _cell("152.70", 393.0, 418.0),
            _cell("20,77,622.00", 433.0, 473.0),
            _cell("77,622.00", 492.0, 522.0),
            _cell("258.00", 557.0, 574.0),
            _cell("7.49", 600.0, 613.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.value == Decimal("2077622.00")
        assert mf.pnl == Decimal("258.00")
        assert mf.return_ == Decimal("7.49")

    def test_parse_mf_holdings_row_returns_zero_placeholder(self):
        """A trailing 0.000 returns placeholder is ignored."""
        block = _block(
            _cell("INF000A01005", 20.0, 75.0),
            _cell("Zero Return Fund", 80.0, 145.0),
            _cell("12345678", 167.0, 198.0),
            _cell("100", 204.0, 235.0),
            _cell("10", 280.0, 305.0),
            _cell("1000", 320.0, 360.0),
            _cell("11", 393.0, 418.0),
            _cell("1100", 433.0, 473.0),
            _cell("100", 486.0, 522.0),
            _cell("0.000", 561.0, 574.0),
        )
        mf = nsdl_p._parse_mf_holdings_row(block)
        assert mf is not None
        assert mf.pnl == Decimal("100")
        assert mf.return_ is None

    def test_parse_mf_holdings_row_rejects_no_isin(self):
        block = _block(_cell("not-an-isin", 20.0, 75.0))
        assert nsdl_p._parse_mf_holdings_row(block) is None

    def test_parsers_reject_empty_block(self):
        """Every row parser returns None on a Block with zero cells."""
        empty = _block()
        assert nsdl_p._parse_equity_row(empty) is None
        assert nsdl_p._parse_summary_mf_row(empty) is None
        assert nsdl_p._parse_mf_holdings_row(empty) is None
        assert cdsl_p._parse_holdings_row(empty) is None
        assert cdsl_p._parse_mf_holdings_row(empty, {}) is None

    def test_parse_summary_mf_row_too_few_numerics(self):
        block = _block(
            _cell("INF000A01002"),
            _cell("Some Fund"),
            _cell("1"),
            _cell("2"),  # only 2 numerics, need ≥ 3
        )
        assert nsdl_p._parse_summary_mf_row(block) is None

    def test_find_period_returns_none(self):
        """`_find_period` returns None when no block's text matches."""
        blocks = [_block(_cell("nothing about a period here"))]
        assert nsdl_p._find_period(blocks) is None
        assert cdsl_p._find_period(blocks) is None

    def test_looks_numeric_handles_empty(self):
        """`_looks_numeric` returns False on empty / whitespace-only
        text (covers the early-out branch in both modules)."""
        assert not nsdl_p._looks_numeric("")
        assert not nsdl_p._looks_numeric("   ")
        assert not cdsl_p._looks_numeric("")
        assert not cdsl_p._looks_numeric("   ")

    def test_looks_numeric_leading_dot_both(self):
        """Sub-unit balances rendered without the leading zero
        (`.196`, `-.5`) must be recognised as numeric in BOTH NSDL and
        CDSL classifiers; the parsers share the regex shape."""
        for fn in (nsdl_p._looks_numeric, cdsl_p._looks_numeric):
            assert fn(".196")
            assert fn("-.5")
            # naked dot must still fail
            assert not fn(".")

    def test_per_account_header_joint_form(self):
        """The NSDL joint-account section header is split across THREE
        blocks: `NSDL Demat Account / ACCOUNT HOLDERS`, broker + first
        owner, then `DP ID:… Client ID:…` + second owner. The look-
        ahead in `_try_per_account_header` should resolve all three to
        a single account key."""
        blocks = [
            _block(
                _cell("NSDL Demat Account"),
                _cell("ACCOUNT HOLDERS"),
                page=11,
            ),
            _block(
                _cell("ACME BROKER LIMITED"),
                _cell("Holder One (PAN:ABCDE1234F)"),
                page=11,
            ),
            _block(
                _cell("DP ID: IN123456 Client ID: 99998888"),
                _cell("Holder Two (PAN:GHIJK5678L)"),
                page=11,
            ),
        ]
        key, consumed = nsdl_p._try_per_account_header(blocks, 0)
        assert key == ("NSDL", "IN123456", "99998888")
        # Three blocks consumed (the header + 2 look-ahead rows).
        assert consumed == 3

    def test_per_account_header_no_dpc_no_match(self):
        """A `NSDL Demat Account` block with no DP/Client info in itself
        or in the next few blocks → no match (returns None)."""
        blocks = [
            _block(_cell("NSDL Demat Account"), page=11),
            _block(_cell("Random unrelated text"), page=11),
            _block(_cell("Another random line"), page=11),
        ]
        key, consumed = nsdl_p._try_per_account_header(blocks, 0)
        assert key is None
        assert consumed == 1

    def test_per_account_header_not_demat(self):
        """A block that doesn't mention `NSDL|CDSL Demat Account` at
        all isn't a section header."""
        blocks = [_block(_cell("Just some text"), page=3)]
        key, consumed = nsdl_p._try_per_account_header(blocks, 0)
        assert key is None
        assert consumed == 1

    def test_summary_demat_row_4_cell(self):
        """Page-2 summary row where broker + DP/Client are joined in a
        single cell with a newline (4 cells total)."""
        block = _block(
            _cell("NSDL Demat Account"),
            _cell("ACME BROKER LIMITED\nDP ID: IN123456 Client ID: 99998888"),
            _cell("12"),
            _cell("1,04,00,929.50"),
            page=2,
        )
        assert nsdl_p._is_summary_demat_row(block)
        ac, key = nsdl_p._account_from_summary_row(block, owners=[])
        assert key == ("NSDL", "IN123456", "99998888")
        assert ac.name == "ACME BROKER LIMITED"
        assert ac.dp_id == "IN123456"
        assert ac.client_id == "99998888"
        assert ac.folios == 12
        assert ac.balance == Decimal("10400929.50")

        assert cdsl_p._is_summary_demat_row(block)
        cdsl_ac, cdsl_key = cdsl_p._account_from_summary_row(block, owners=[])
        assert cdsl_key == ("NSDL", "IN123456", "99998888")
        assert cdsl_ac.name == "ACME BROKER LIMITED"
        assert cdsl_ac.folios == 12
        assert cdsl_ac.balance == Decimal("10400929.50")

    def test_summary_demat_row_5_cell(self):
        """5-cell variant: broker name and DP/Client line as separate
        cells (observed on CDSL rows in some NSDL CAS layouts)."""
        block = _block(
            _cell("CDSL Demat Account"),
            _cell("BETA BROKER LIMITED"),
            _cell("DP ID:11112222 Client ID:33334444"),
            _cell("25"),
            _cell("97,34,823.11"),
            page=2,
        )
        assert nsdl_p._is_summary_demat_row(block)
        ac, key = nsdl_p._account_from_summary_row(block, owners=[])
        assert key == ("CDSL", "11112222", "33334444")
        assert ac.name == "BETA BROKER LIMITED"
        assert ac.folios == 25
        assert ac.balance == Decimal("9734823.11")

        assert cdsl_p._is_summary_demat_row(block)
        cdsl_ac, cdsl_key = cdsl_p._account_from_summary_row(block, owners=[])
        assert cdsl_key == ("CDSL", "11112222", "33334444")
        assert cdsl_ac.name == "BETA BROKER LIMITED"
        assert cdsl_ac.folios == 25
        assert cdsl_ac.balance == Decimal("9734823.11")

    def test_summary_demat_row_reconstructs_broker_split_across_cells(self):
        block = _block(
            _cell("CDSL Demat Account"),
            _cell("EXAMPLE BROKER PRIVATE"),
            _cell("LIMITED\nDP ID:11112222 Client ID:33334444"),
            _cell("25"),
            _cell("97,34,823.11"),
            page=2,
        )

        ac, key = cdsl_p._account_from_summary_row(block, owners=[])

        assert key == ("CDSL", "11112222", "33334444")
        assert ac.name == "EXAMPLE BROKER PRIVATE LIMITED"

    def test_summary_demat_row_rejects_wrong_cell_count(self):
        # 3 cells: too short.
        block = _block(
            _cell("NSDL Demat Account"),
            _cell("BROKER\nDP ID: IN123456 Client ID: 99998888"),
            _cell("12"),
            page=2,
        )
        assert not nsdl_p._is_summary_demat_row(block)
        assert not cdsl_p._is_summary_demat_row(block)

    def test_parse_bond_summary_row(self):
        """NSDL-flavour summary bonds row — discriminates frequency
        (text) from coupon-rate (numeric) within the shared x-band."""
        block = _block(
            _cell("INE000A07001", 20.7, 67.1),
            _cell("EXAMPLE BOND\nISSUER\nLIMITED", 93.2, 168.2),
            _cell("Once a year", 185.8, 223.7),  # frequency text
            _cell("8.10", 198.0, 211.0),  # coupon rate numeric
            _cell("05-Mar-2022", 250.9, 290.3),
            _cell("200", 354.3, 365.4),
            _cell("1,000.00", 442.6, 468.7),
            _cell("2,00,000.00", 538.2, 574.7),
        )
        bd = nsdl_p._parse_bond_summary_row(block)
        assert bd is not None
        assert bd.isin == "INE000A07001"
        assert bd.name == "EXAMPLE BOND ISSUER LIMITED"
        assert bd.coupon_rate == Decimal("8.10")
        assert bd.coupon_frequency == "Once a year"
        assert bd.maturity_date == "05-Mar-2022"
        assert bd.num_bonds == Decimal("200")
        assert bd.face_value == Decimal("1000.00")
        assert bd.value == Decimal("200000.00")
        # Detailed-only fields stay None.
        assert bd.market_price is None

    def test_parse_bond_summary_row_rejects_non_isin(self):
        block = _block(_cell("Not an ISIN"), _cell("..."))
        assert nsdl_p._parse_bond_summary_row(block) is None

    def test_parse_bond_summary_row_rejects_empty(self):
        block = _block()
        assert nsdl_p._parse_bond_summary_row(block) is None

    def test_parse_bond_detailed_row(self):
        """CDSL-flavour 13-cell detailed bonds row."""
        block = _block(
            _cell("INE000A07002"),
            _cell("EXAMPLE BOND ISSUER LIMITED 8.71% NCD"),
            _cell("100.000"),
            _cell("100.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("1,276.47"),
            _cell("1,27,647.00"),
        )
        bd = nsdl_p._parse_bond_detailed_row(block)
        assert bd is not None
        assert bd.isin == "INE000A07002"
        assert bd.num_bonds == Decimal("100.000")
        assert bd.market_price == Decimal("1276.47")
        assert bd.value == Decimal("127647.00")
        # Summary-only fields stay None.
        assert bd.coupon_rate is None
        assert bd.face_value is None
        assert bd.maturity_date is None

    def test_sgb_section_routes_detailed_rows_to_bonds(self):
        """An SGB table reuses the detailed header; its row must parse as a bond."""
        sec = nsdl_p._section_marker_kind(_block(_cell("Sovereign Gold Bonds (SGB)")))
        header = _block(
            _cell("ISIN"),
            _cell("Security"),
            _cell("Current Bal."),
            _cell("Market Price / Face Value"),
            _cell("Value in"),
        )
        assert nsdl_p._detect_mode_from_header(header, sec) == "bonds_detailed"
        block = _block(
            _cell("IN0099990001"),
            _cell("GOVT OF INDIA 2.50% SGB TEST SERIES"),
            _cell("10.000"),
            *[_cell("0.000") for _ in range(8)],
            _cell("5,000.00"),
            _cell("50,000.00"),
        )
        bd = nsdl_p._parse_bond_detailed_row(block)
        assert bd is not None
        assert bd.isin == "IN0099990001"
        assert bd.num_bonds == Decimal("10.000")
        assert bd.market_price == Decimal("5000.00")
        assert bd.value == Decimal("50000.00")

    def test_parse_bond_detailed_row_rejects_non_isin(self):
        block = _block(_cell("Subtotal"), _cell("..."))
        assert nsdl_p._parse_bond_detailed_row(block) is None

    def test_parse_detailed_mf_row(self):
        """CDSL-flavour 'Mutual Funds (M)' detailed row — INF ISIN."""
        block = _block(
            _cell("INF000A01001"),
            _cell("EXAMPLE FUND HOUSE"),
            _cell("22,994.003"),
            _cell("22,994.003"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("0.000"),
            _cell("22.55"),
            _cell("5,18,399.80"),
        )
        mf = nsdl_p._parse_detailed_mf_row(block)
        assert mf is not None
        assert mf.isin == "INF000A01001"
        assert mf.balance == Decimal("22994.003")
        assert mf.nav == Decimal("22.55")
        assert mf.value == Decimal("518399.80")

    def test_parse_detailed_mf_row_rejects_equity_isin(self):
        """Equity ISIN (INE…) must NOT match the MF detailed parser."""
        block = _block(
            _cell("INE000A07002"),
            _cell("Some equity"),
            _cell("100"),
            _cell("1000"),
            _cell("100000"),
        )
        assert nsdl_p._parse_detailed_mf_row(block) is None


class TestISINSearchFallback:
    """The direct-ISIN fallback path activates when the primary
    (scheme, rta, rta_code) lookup misses but the caller hinted at an
    inline ISIN parsed from the scheme header."""

    def test_direct_isin_fallback(self):
        from casparser.parsers._isin import isin_search

        # Garbage rta/rta_code but real ISIN → fallback path resolves.
        isin, amfi, scheme_type = isin_search(
            "scheme name doesn't matter",
            "BAD_RTA",
            "bogus_code",
            isin="INF846K01EW2",
        )
        assert isin == "INF846K01EW2"
        assert amfi == "120503"
        assert scheme_type == "EQUITY"

    def test_direct_isin_fallback_unknown_isin(self):
        """An unknown ISIN with no other lookup keys returns nones."""
        from casparser.parsers._isin import isin_search

        isin, amfi, scheme_type = isin_search(
            "",
            "BAD",
            "bogus",
            isin="INF000X00X00",
        )
        # No match anywhere → all None.
        assert isin is None
        assert amfi is None
        assert scheme_type is None


class TestBatchISINMetadata:
    """`batch_isin_metadata` backfills (amfi, type) for demat MF holdings,
    which depository statements carry by ISIN only."""

    def test_resolves_known_isins(self):
        from casparser.parsers._isin import batch_isin_metadata

        # Duplicate + falsy entries are de-duped / ignored.
        meta = batch_isin_metadata(["INF846K01EW2", "INF846K01EW2", "", "INF174V01317"])
        assert meta["INF846K01EW2"] == ("120503", "EQUITY")
        assert meta["INF174V01317"] == ("141224", "EQUITY")

    def test_unknown_isin_maps_to_nones(self):
        from casparser.parsers._isin import batch_isin_metadata

        meta = batch_isin_metadata(["INF000X00X00"])
        assert meta["INF000X00X00"] == (None, None)

    def test_empty_input_returns_empty(self):
        from casparser.parsers._isin import batch_isin_metadata

        assert batch_isin_metadata([]) == {}
        assert batch_isin_metadata(["", None]) == {}


def _atom(text: str, x_left=100.0, x_right=200.0, y_top=500.0, y_bot=490.0) -> Atom:
    """Synthetic Atom for column-join tests."""
    return Atom(x_left, x_right, y_top, y_bot, text, "Helvetica", stream_seq=0)


class TestDedupeOverlapping:
    """Text drawn twice (accessibility layer or shadow overlay) is kept once."""

    def test_drops_same_line_copy(self):
        atoms = [_atom("NSDL Demat Account"), _atom("NSDL Demat Account", x_left=100.4)]
        assert pageobj_p._dedupe_overlapping(atoms) == atoms[:1]

    def test_drops_shifted_shadow_copy(self):
        atoms = [
            _atom("NSDL Demat Account"),
            _atom("NSDL Demat Account", x_left=101.0, x_right=201.0, y_top=499.07, y_bot=489.07),
        ]
        assert pageobj_p._dedupe_overlapping(atoms) == atoms[:1]

    @pytest.mark.parametrize(
        "other",
        [
            _atom("CDSL Demat Account", y_top=499.07),
            _atom("NSDL Demat Account", x_left=300.0, x_right=400.0),
            _atom("NSDL Demat Account", y_top=493.0, y_bot=483.0),
        ],
        ids=["different-text", "other-column", "next-row"],
    )
    def test_keeps_distinct_atoms(self, other):
        atoms = [_atom("NSDL Demat Account"), other]
        assert pageobj_p._dedupe_overlapping(atoms) == atoms

    def test_shadowed_summary_row_still_matches_demat_type(self):
        text = "NSDL Demat Account"
        atoms = [
            _atom(text, x_left=30.0, x_right=130.0),
            _atom(text, x_left=31.0, x_right=131.0, y_top=499.07, y_bot=489.07),
        ]
        (block,) = blocks_from_atoms([pageobj_p._dedupe_overlapping(atoms)])
        assert [c.text for c in block.cells] == [text]
        assert nsdl_p.DEMAT_TYPE_RE.match(block.cells[0].text)


class TestSoftHyphen:
    """Reconstruction of tokens (notably ISINs) that a CAS generator
    soft-wrapped across lines with a U+00AD soft hyphen. Regression
    guard for CDSL issue #127 — `INF179K01<SHY>WN9` was being dropped
    because neither the wrapped fragment nor the leftover matched the
    anchored ISIN regex."""

    def test_embedded_soft_hyphen_single_atom(self):
        """A single atom carrying an embedded soft hyphen
        (`INF179K01\\u00adWN9`) is normalised to the clean ISIN."""
        out = _join_column_atoms([_atom(f"INF179K01{SOFT_HYPHEN}WN9")])
        assert out == "INF179K01WN9"
        assert cdsl_p.INF_ISIN_RE.match(out)

    def test_trailing_soft_hyphen_split_across_two_atoms(self):
        """The wrap case: `INF179K01\\u00ad` on one line, `WN9` on the
        next (same column). The trailing soft hyphen splices the
        continuation on with no separator."""
        atoms = [
            _atom(f"INF179K01{SOFT_HYPHEN}", y_top=500.0, y_bot=492.0),
            _atom("WN9", y_top=491.0, y_bot=483.0),
        ]
        out = _join_column_atoms(atoms)
        assert out == "INF179K01WN9"
        assert cdsl_p.INF_ISIN_RE.match(out)

    def test_normal_multiline_cell_unchanged(self):
        """A genuine multi-line cell (scheme name) with no soft hyphen
        still joins with newlines — no behavioural change."""
        atoms = [
            _atom("HDFC Small Cap Fund -", y_top=500.0, y_bot=492.0),
            _atom("Direct Growth Plan", y_top=491.0, y_bot=483.0),
        ]
        out = _join_column_atoms(atoms)
        assert out == "HDFC Small Cap Fund -\nDirect Growth Plan"

    def test_chained_continuation(self):
        """Defensive: a token wrapped across three fragments still
        reconstructs (two consecutive soft-hyphen continuations)."""
        atoms = [
            _atom(f"INF179{SOFT_HYPHEN}"),
            _atom(f"K01{SOFT_HYPHEN}"),
            _atom("WN9"),
        ]
        assert _join_column_atoms(atoms) == "INF179K01WN9"

    def test_cells_from_block_reconstructs_isin(self):
        """End-to-end through `_cells_from_block_atoms`: two same-column
        atoms (the soft-hyphen-wrapped ISIN) collapse into one cell
        whose text is a valid ISIN."""
        atoms = [
            _atom(f"INF179K01{SOFT_HYPHEN}", x_left=100, x_right=200, y_top=500, y_bot=492),
            _atom("WN9", x_left=100, x_right=180, y_top=491, y_bot=483),
        ]
        cells = _cells_from_block_atoms(atoms)
        assert len(cells) == 1
        assert cells[0].text == "INF179K01WN9"
        assert cdsl_p.INF_ISIN_RE.match(cells[0].text)


def _mf_row(columns):
    """One CDSL MF holdings row from atoms: `columns` maps x_left to the
    cell's lines, top to bottom, 7 pt apart."""
    columns = {
        **columns,
        167.0: ["1234567890"],
        219.0: ["DIRECT"],
        269.0: ["100.000"],
        299.0: ["25.0000"],
        348.0: ["2,000.00"],
        398.0: ["2,500.00"],
    }
    atoms = [
        Atom(x, x + 4.0 * len(text), 500.0 - 7 * i, 494.0 - 7 * i, text, "Helvetica")
        for x, lines in columns.items()
        for i, text in enumerate(lines)
    ]
    (block,) = blocks_from_atoms([atoms])
    return block


def test_line_end_hyphen_is_read_from_a_pdf(tmp_path):
    """PDFium reports the hyphen of "LIMITED-" / "EQUITY SHARES" as U+0002."""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    doc = raw.FPDF_CreateNewDocument()
    page = raw.FPDFPage_New(doc, 0, 595, 842)
    for y, text in [(700, "FICTIVA LIMITED-"), (691, "EQUITY SHARES OF RS 1/-")]:
        obj = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", ctypes.c_float(8))
        buf = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
        raw.FPDFText_SetText(obj, ctypes.cast(buf, ctypes.POINTER(raw.FPDF_WCHAR)))
        raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 60, y)
        raw.FPDFPage_InsertObject(page, obj)
    raw.FPDFPage_GenerateContent(page)
    raw.FPDF_ClosePage(page)
    path = tmp_path / "wrapped.pdf"
    pdfium.PdfDocument(doc).save(path)

    (atoms,) = pageobj_p.extract_atoms(str(path), "")
    assert [a.text.strip() for a in atoms] == ["FICTIVA LIMITED-", "EQUITY SHARES OF RS 1/-"]
    cell = _join_column_atoms(atoms)
    assert pageobj_p.one_line(cell) == "FICTIVA LIMITED-EQUITY SHARES OF RS 1/-"


class TestLineEndHyphenISIN:
    """Recover an ISIN wrapped at a line-end hyphen (issue #163)."""

    @pytest.mark.parametrize(
        "name, isin",
        [
            (
                ["FFCDG - Fictiva Flexi Cap Fund - Direct", "Plan - Growth"],
                ["INF000K01A-", "B8"],
            ),
            # A soft hyphen continues the second line.
            (
                ["FFCDG - Fictiva Flexi Cap Fund - Direct", "Plan - Growth"],
                ["INF-", f"000K01{SOFT_HYPHEN}", "AB8"],
            ),
            # The name ends in a hyphen too.
            (["FFCDG - FICTIVA FLEXI CAP", "FUND-DIRECT PLAN-GROWTH-"], ["INF000K01A-", "B8"]),
        ],
    )
    def test_wrapped_isin_is_rejoined(self, name, isin):
        block = _mf_row({22.0: name, 112.0: isin})
        assert len(block.cells) == 8
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.isin == "INF000K01AB8"
        assert mf.name == " ".join(name)
        assert mf.folio == "1234567890"
        assert mf.balance == Decimal("100.000")
        assert mf.value == Decimal("2500.00")

    def test_wrapped_name_joins_at_its_hyphen(self):
        block = _mf_row(
            {
                22.0: ["FFCDG - FICTIVA MF-", "FICTIVA FLEXI CAP -", "GROWTH"],
                112.0: ["INF000K01AB8"],
            }
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf.name == "FFCDG - FICTIVA MF-FICTIVA FLEXI CAP - GROWTH"
        # The name can also be split over two cells.
        assert pageobj_p.one_line("AFTER SUB-", " DIVISION OF\nRS 1/-", "", "EACH") == (
            "AFTER SUB-DIVISION OF RS 1/- EACH"
        )

    @pytest.mark.parametrize("isin", [["INF000K01AB8"], ["INF000K01A-", "B8"]])
    def test_isin_wins_over_wrapped_name(self, isin):
        # The indented name cell can also rejoin into a checksum-valid ISIN.
        block = _mf_row(
            {
                22.0: ["FFCDG - Fictiva Infra Green Fund -"],
                60.0: ["INFRAGREEN-", "13"],
                112.0: isin,
            }
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.isin == "INF000K01AB8"
        assert mf.name == "FFCDG - Fictiva Infra Green Fund - INFRAGREEN-13"
        assert mf.folio == "1234567890"
        assert mf.balance == Decimal("100.000")
        assert mf.value == Decimal("2500.00")

    @pytest.mark.parametrize(
        "isin",
        [
            pytest.param(["INF000K01A-", "B7"], id="bad-check-digit"),
            pytest.param(["INF000K01A-", "B\uff18"], id="non-ascii-check-digit"),
            pytest.param(["INF000K01A-B8"], id="inline-marker"),
        ],
    )
    def test_invalid_wrapped_isin_is_rejected(self, isin):
        block = _mf_row({22.0: ["FFCDG - Fictiva Flexi Cap Fund"], 112.0: isin})
        assert cdsl_p._parse_mf_holdings_row(block, {}) is None


class TestMissingISINMFHoldings:
    """Resolve CDSL MF holdings printed without an ISIN cell (issue #163)."""

    @staticmethod
    def _scheme_db(path):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "CREATE TABLE scheme(id INTEGER PRIMARY KEY, name TEXT, isin TEXT, "
                "amfi_code TEXT, type TEXT, rta TEXT, rta_code TEXT, amc_code TEXT)"
            )
            conn.executemany(
                "INSERT INTO scheme(name, isin, amfi_code, type, rta, rta_code, amc_code) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        "ADITYA BIRLA SUN LIFE CORPORATE BOND FUND - GROWTH-DIRECT PLAN",
                        "INF209K01S38",
                        "119533",
                        "DEBT",
                        "CAMS",
                        "B32Z",
                        "32Z",
                    ),
                    (
                        "Franklin India Prima Fund - IDCW - Payout",
                        "INF090I01726",
                        "100473",
                        "EQUITY",
                        "FRANKLIN",
                        "FTI001",
                        "001",
                    ),
                    (
                        "Franklin India Prima Fund - IDCW - Reinvestment",
                        "INF090I01734",
                        "100474",
                        "EQUITY",
                        "FRANKLIN",
                        "FTI001",
                        "001",
                    ),
                    (
                        "HDFC FLEXICAP FUND - IDCW PAYOUT OPTION",
                        "INF179K01582",
                        "101762",
                        "EQUITY",
                        "CAMS",
                        "H01",
                        "01",
                    ),
                    (
                        "KOTAK BANKING AND PSU FUND - GROWTH",
                        "INF174K01FO3",
                        "114456",
                        "DEBT",
                        "CAMS",
                        "K01",
                        "01",
                    ),
                ],
            )

    def test_resolves_unique_amc_code_from_db(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._scheme_db(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        block = _mf_row(
            {
                22.0: ["32Z - Aditya Birla Sun Life Corporate Bond Fund -", "Direct Plan - Growth"],
            }
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.isin == "INF209K01S38"
        assert mf.folio == "1234567890"
        assert mf.balance == Decimal("100.000")
        assert mf.value == Decimal("2500.00")

    def test_disambiguates_shared_amc_code_by_name(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._scheme_db(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        payout = _mf_row({22.0: ["001 - Franklin India Prima Fund - IDCW - Payout"]})
        reinv = _mf_row({22.0: ["001 - Franklin India Prima Fund - IDCW - Reinvestment"]})
        kotak = _mf_row({22.0: ["01 - Kotak Banking and PSU Fund - Growth"]})

        assert cdsl_p._parse_mf_holdings_row(payout, {}).isin == "INF090I01726"
        assert cdsl_p._parse_mf_holdings_row(reinv, {}).isin == "INF090I01734"
        assert cdsl_p._parse_mf_holdings_row(kotak, {}).isin == "INF174K01FO3"

    def test_wrapped_name_and_wrapped_folio_without_isin(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._scheme_db(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        block = _block(
            _cell("32Z - Aditya Birla Sun Life", 22, 100),
            _cell("Corporate Bond Fund - Direct Plan - Growth", 60, 140),
            _cell("910121125", 167, 200),
            _cell("82/0", 205, 225),
            _cell("DIRECT", 240, 280),
            _cell("100.000", 300, 330),
            _cell("25.0000", 350, 380),
            _cell("2000.00", 400, 430),
            _cell("2500.00", 450, 480),
        )
        mf = cdsl_p._parse_mf_holdings_row(block, {})
        assert mf is not None
        assert mf.isin == "INF209K01S38"
        assert mf.folio == "91012112582/0"
        assert mf.value == Decimal("2500.00")

    def test_uses_scheme_meta_and_ignores_invalid_meta_isin(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._scheme_db(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        block = _mf_row({22.0: ["99X - Custom Scheme Name - Direct Growth"]})
        meta = {
            "99X": [
                {
                    "scheme_code": "99X",
                    "scheme_name": "Custom Scheme Name - Direct Growth",
                    "folio": "1234567890",
                    "isin": "INF999A01BC1",
                    "ucc": "UCC123",
                }
            ]
        }
        mf = cdsl_p._parse_mf_holdings_row(block, meta)
        assert mf is not None
        assert mf.isin == "INF999A01BC1"
        assert mf.ucc == "UCC123"

        # Invalid ISIN token in scheme_meta (e.g. "UCC" when ISIN: was blank) falls back to DB.
        b_db = _mf_row(
            {22.0: ["32Z - Aditya Birla Sun Life Corporate Bond Fund - Direct Plan - Growth"]}
        )
        bad_meta = {"32Z": [{"scheme_code": "32Z", "isin": "UCC", "ucc": "U99"}]}
        mf_db = cdsl_p._parse_mf_holdings_row(b_db, bad_meta)
        assert mf_db is not None
        assert mf_db.isin == "INF209K01S38"
        assert mf_db.ucc == "U99"

    def test_invalid_wrapped_isin_still_rejected_with_known_code(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._scheme_db(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        block = _mf_row(
            {
                22.0: ["32Z - Aditya Birla Sun Life Corporate Bond Fund"],
                112.0: ["INF209K01S-", "37"],
            }
        )
        assert cdsl_p._parse_mf_holdings_row(block, {}) is None

    def test_unknown_code_or_legacy_db_returns_none(self, tmp_path, monkeypatch):
        import sqlite3
        from contextlib import closing

        db = tmp_path / "legacy.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE other(id INTEGER PRIMARY KEY)")
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        block = _mf_row({22.0: ["32Z - Aditya Birla Sun Life Corporate Bond Fund"]})
        assert cdsl_p._parse_mf_holdings_row(block, {}) is None

        # Name mismatch against DB also rejected.
        scheme_db = tmp_path / "isin.db"
        self._scheme_db(scheme_db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(scheme_db))
        mismatch = _mf_row({22.0: ["32Z - Completely Different Equity Fund"]})
        assert cdsl_p._parse_mf_holdings_row(mismatch, {}) is None


class TestCDSLBalanceWarnings:
    """Warn in parse_warnings when CDSL holdings don't sum to stated account balance."""

    @staticmethod
    def _run_parse_cdsl(monkeypatch, blocks):
        from casparser.types import InvestorInfo

        monkeypatch.setattr(cdsl_p.pageobj, "extract_atoms", lambda *a, **kw: [])
        monkeypatch.setattr(cdsl_p.pageobj, "blocks_from_atoms", lambda _atoms: blocks)
        monkeypatch.setattr(
            cdsl_p,
            "extract_nsdl_cdsl_investor",
            lambda *a, **kw: InvestorInfo(name="Test", email="", address="", mobile=""),
        )
        return cdsl_p.parse_cdsl("dummy.pdf", "")

    def test_warns_when_holdings_miss_account_balance(self, monkeypatch, tmp_path):
        db = tmp_path / "empty.db"
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "CREATE TABLE scheme(id INTEGER PRIMARY KEY, name TEXT, isin TEXT, amc_code TEXT)"
            )
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        blocks = [
            Block(
                page=2,
                cells=[
                    _cell("Mutual Fund Folios", 20, 120),
                    _cell("2 Folios", 140, 180),
                    _cell("2", 200, 220),
                    _cell("5,000.00", 300, 360),
                ],
            ),
            Block(page=3, cells=[_cell("MUTUAL FUND UNITS HELD AS ON 30-06-2022", 20, 300)]),
            Block(
                page=3,
                cells=_mf_row(
                    {22.0: ["FFCDG - Fictiva Flexi Cap Fund"], 112.0: ["INF000K01AB8"]}
                ).cells,
            ),
            # Unresolvable missing-ISIN row gets dropped; balance 5,000 != 2,500.
            Block(page=3, cells=_mf_row({22.0: ["NOPE - Unlisted Fund"]}).cells),
        ]
        data = self._run_parse_cdsl(monkeypatch, blocks)
        assert len(data.accounts) == 1
        assert len(data.accounts[0].mutual_funds) == 1
        left_out, balance = data.parse_warnings
        assert "scheme code NOPE printed no ISIN" in left_out and "left out" in left_out
        assert "2500.00" in balance and "5000.00" in balance

    def test_no_warning_when_balance_matches(self, monkeypatch):
        blocks = [
            Block(
                page=2,
                cells=[
                    _cell("Mutual Fund Folios", 20, 120),
                    _cell("1 Folio", 140, 180),
                    _cell("1", 200, 220),
                    _cell("2,500.00", 300, 360),
                ],
            ),
            Block(page=3, cells=[_cell("MUTUAL FUND UNITS HELD AS ON 30-06-2022", 20, 300)]),
            Block(
                page=3,
                cells=_mf_row(
                    {22.0: ["FFCDG - Fictiva Flexi Cap Fund"], 112.0: ["INF000K01AB8"]}
                ).cells,
            ),
        ]
        data = self._run_parse_cdsl(monkeypatch, blocks)
        assert data.parse_warnings == []


class TestBatchEquitySymbols:
    """`batch_equity_symbols` backfills (symbol, exchange) for demat equity
    holdings, which depository statements carry by ISIN only."""

    @staticmethod
    def _isin_db_with_symbols(path):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "CREATE TABLE isin(isin NOT NULL PRIMARY KEY, name, issuer, type, "
                "status, symbol, exchange, last_seen)"
            )
            conn.executemany(
                "INSERT INTO isin(isin, name, issuer, type, status, symbol, exchange, "
                "last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        "INE002A01018",
                        "Reliance",
                        "RIL",
                        "EQUITY SHARES",
                        "ACTIVE",
                        "RELIANCE",
                        "NSE",
                        "2026-06-01",
                    ),
                    # A bond with no listed symbol -- must not appear in the map.
                    (
                        "INE111A07011",
                        "Some SGB",
                        "RBI",
                        "SOVEREIGN GOLD BOND",
                        "ACTIVE",
                        None,
                        None,
                        "2026-06-01",
                    ),
                ],
            )

    def test_resolves_symbols(self, tmp_path, monkeypatch):
        from casparser.parsers._isin import batch_equity_symbols

        db = tmp_path / "isin.db"
        self._isin_db_with_symbols(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        out = batch_equity_symbols(["INE002A01018", "INE002A01018", "", "INE111A07011"])
        assert out["INE002A01018"] == ("RELIANCE", "NSE")
        # Bond carries no symbol -> excluded entirely.
        assert "INE111A07011" not in out

    def test_unknown_isin_absent(self, tmp_path, monkeypatch):
        from casparser.parsers._isin import batch_equity_symbols

        db = tmp_path / "isin.db"
        self._isin_db_with_symbols(db)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        assert batch_equity_symbols(["INE000X00X00"]) == {}

    def test_legacy_db_without_symbol_columns_returns_empty(self, tmp_path, monkeypatch):
        # A DB built before the symbol columns existed resolves nothing here
        # (graceful degradation) rather than raising.
        import sqlite3
        from contextlib import closing

        from casparser.parsers._isin import batch_equity_symbols

        db = tmp_path / "isin.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "CREATE TABLE isin(isin NOT NULL PRIMARY KEY, name, issuer, type, "
                "status, last_seen)"
            )
            conn.execute(
                "INSERT INTO isin VALUES (?, ?, ?, ?, ?, ?)",
                ("INE002A01018", "Reliance", "RIL", "EQUITY SHARES", "ACTIVE", "2026-06-01"),
            )
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        assert batch_equity_symbols(["INE002A01018"]) == {}

    def test_empty_input_returns_empty(self):
        from casparser.parsers._isin import batch_equity_symbols

        assert batch_equity_symbols([]) == {}
        assert batch_equity_symbols(["", None]) == {}


class TestEquityModelSymbolFields:
    """The Equity model gained symbol/exchange; construction stays robust."""

    def test_symbol_exchange_default_none_and_decimals_still_parse(self):
        from casparser.types import Equity

        eq = Equity(isin="INE002A01018", num_shares="1,000", price="1,234.50", value="12,34,500")
        assert eq.symbol is None
        assert eq.exchange is None
        assert eq.num_shares == Decimal("1000")
        assert eq.price == Decimal("1234.50")

    def test_constructing_with_symbol_does_not_break_fix_float(self):
        from casparser.types import Equity

        eq = Equity(
            isin="INE002A01018",
            num_shares="5",
            price="10",
            value="50",
            symbol="RELIANCE",
            exchange="NSE",
        )
        assert eq.symbol == "RELIANCE"
        assert eq.exchange == "NSE"


class TestEnrichDematEquities:
    """End-to-end backfill: parsed equities get a symbol from the ISIN DB."""

    def test_enriches_equity_symbol(self, tmp_path, monkeypatch):
        import sqlite3
        from contextlib import closing

        from casparser.enums import FileType
        from casparser.parsers import _enrich_demat_equities
        from casparser.types import (
            DematAccount,
            DematOwner,
            Equity,
            InvestorInfo,
            NSDLCASData,
            StatementPeriod,
        )

        db = tmp_path / "isin.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "CREATE TABLE isin(isin NOT NULL PRIMARY KEY, name, issuer, type, "
                "status, symbol, exchange, last_seen)"
            )
            conn.execute(
                "INSERT INTO isin VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "INE002A01018",
                    "Reliance",
                    "RIL",
                    "EQUITY SHARES",
                    "ACTIVE",
                    "RELIANCE",
                    "NSE",
                    "2026-06-01",
                ),
            )
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))

        data = NSDLCASData(
            accounts=[
                DematAccount(
                    name="ACME Demat",
                    type="NSDL",
                    folios=1,
                    balance=Decimal("100"),
                    owners=[DematOwner(name="A B", PAN="ABCDE1234F")],
                    equities=[
                        Equity(isin="INE002A01018", num_shares="10", price="10", value="100"),
                        Equity(isin="INE000X00X00", num_shares="5", price="2", value="10"),
                    ],
                    mutual_funds=[],
                )
            ],
            statement_period=StatementPeriod(**{"from": "2026-01-01", "to": "2026-03-31"}),
            investor_info=InvestorInfo(name="A B", email="a@b.com", address="x", mobile="9"),
            file_type=FileType.NSDL,
        )
        out = _enrich_demat_equities(data)
        eqs = {e.isin: e for e in out.accounts[0].equities}
        assert eqs["INE002A01018"].symbol == "RELIANCE"
        assert eqs["INE002A01018"].exchange == "NSE"
        # Unresolved ISIN stays None, doesn't raise.
        assert eqs["INE000X00X00"].symbol is None


class TestNPS:
    """CDSL NPS holdings parser (`cdsl._parse_nps`). Blocks mirror the real
    layout: each scheme spans a name-line-1 (+fund-mgr-1), an interleaved
    units/nav line, and a name-line-2 (+fund-mgr-2)."""

    @staticmethod
    def _scheme_blocks(asset: str, tier_word: str, units: str, nav: str, y: int):
        # name/fund-manager wrap across two lines; numerics sit between them.
        return [
            _block(
                _cell("NPS TRUST- A/C HDFC PENSION FUND", 223, 2000, y, y - 40),
                _cell("HDFC PENSION FUND MANAGEMENT", 2223, 3800, y, y - 40),
            ),
            _block(
                _cell(units, 4379, 5100, y - 45, y - 85),
                _cell(nav, 5457, 5900, y - 45, y - 85),
            ),
            _block(
                _cell(
                    f"MANAGEMENT LIMITED SCHEME {asset} - TIER {tier_word}",
                    223,
                    2000,
                    y - 90,
                    y - 130,
                ),
                _cell("LIMITED", 2223, 3000, y - 90, y - 130),
            ),
        ]

    def _nps_blocks(self):
        blocks = [
            _block(_cell("NPS-SP : PROT PRAN ID : 110099887766", 205, 4000, 7000, 6960)),
            _block(
                _cell(
                    "STATEMENT OF TRANSACTIONS FOR THE PERIOD FROM 01-04-2025 TO 31-03-2026",
                    1048,
                    5000,
                    6800,
                    6760,
                )
            ),
            # a transaction row mentioning NPS TRUST — must NOT be parsed as a holding
            _block(
                _cell("02-Feb-2026", 218, 700, 6700, 6660),
                _cell(
                    "NPS TRUST- A/C HDFC PENSION FUND MANAGEMENT LIMITED SCHEME G - TIER I",
                    829,
                    2000,
                    6700,
                    6660,
                ),
                _cell("CR", 3551, 3700, 6700, 6660),
                _cell("17,828.64", 4177, 4600, 6700, 6660),
            ),
            _block(_cell("HOLDING STATEMENT AS ON 31-03-2026", 2044, 4000, 6392, 6352)),
        ]
        blocks += self._scheme_blocks("G", "I", "45,982.3138", "27.6140", 6137)
        blocks += self._scheme_blocks("E", "I", "12,000.0000", "50.0000", 5900)
        blocks.append(
            _block(_cell("Portfolio Value ` 8,69,755.61 as on 31-03-2026", 239, 3000, 5433, 5393))
        )
        return blocks

    def test_parse_nps_holdings(self):
        nps = cdsl_p._parse_nps(self._nps_blocks())
        assert nps is not None
        assert nps.nps_sp == "PROT"
        assert nps.pran == "110099887766"
        assert nps.value == Decimal("869755.61")
        assert len(nps.schemes) == 2  # transaction row not counted
        g, e = nps.schemes
        assert g.asset_class == "G" and g.tier == "I"
        assert g.units == Decimal("45982.3138") and g.nav == Decimal("27.6140")
        assert g.value == Decimal("1269755.61")  # units * nav
        assert g.fund_manager == "HDFC PENSION FUND MANAGEMENT LIMITED"
        assert e.asset_class == "E" and e.value == Decimal("600000.00")

    def test_parse_nps_skips_redacted_scheme(self):
        # A scheme whose units/nav are blank (redacted) yields no numerics -> skipped.
        blocks = [
            _block(_cell("HOLDING STATEMENT AS ON 31-03-2026", 2044, 4000, 6392, 6352)),
            _block(
                _cell("NPS TRUST- A/C HDFC PENSION FUND", 223, 2000, 6137, 6097),
                _cell("HDFC PENSION FUND MANAGEMENT", 2223, 3800, 6137, 6097),
            ),
            _block(_cell("MANAGEMENT LIMITED SCHEME C - TIER I", 223, 2000, 6046, 6006)),
            _block(_cell("Portfolio Value ` 5,00,000.00 as on 31-03-2026", 239, 3000, 5433, 5393)),
        ]
        nps = cdsl_p._parse_nps(blocks)
        assert nps is not None
        assert nps.value == Decimal("500000.00")
        assert nps.schemes == []

    def test_parse_nps_absent_returns_none(self):
        blocks = [
            _block(_cell("HOLDING STATEMENT AS ON 31-03-2026", 2044, 4000, 100, 60)),
            _block(_cell("INE000A01001", 20, 75, 50, 10), _cell("SOME EQUITY", 80, 200, 50, 10)),
        ]
        assert cdsl_p._parse_nps(blocks) is None

    def test_parse_nps_scheme_spanning_page_break(self):
        """A scheme row straddling a page break must not absorb the next
        page's furniture (bank header, tab bar, investor name, column header,
        footer), and the scheme/fund-manager split must not depend on a fixed
        x (fund manager here sits at x=1000, below the old threshold)."""
        blocks = [
            _block(_cell("HOLDING STATEMENT AS ON 31-05-2026", 2044, 4000, 700, 660)),
            # scheme line 1 (name @200, fund-manager @1000) + units/nav
            _block(
                _cell("NPS TRUST A/C HDFC PENSION FUND", 200, 900, 600, 560),
                _cell("HDFC PENSION FUND MANAGEMENT", 1000, 1800, 600, 560),
            ),
            _block(
                _cell("45,982.3138", 4000, 4600, 555, 515), _cell("27.6140", 5000, 5400, 555, 515)
            ),
            # --- page break: furniture that must be skipped ---
            _block(_cell("Central Depository Services (India) Limited", 2000, 3500, 550, 510)),
            _block(
                _cell(
                    "CONSOLIDATED ACCOUNT STATEMENT (CAS) FOR SECURITIES HELD IN DEMAT",
                    800,
                    4000,
                    540,
                    500,
                )
            ),
            _block(_cell("VINEET MENON", 250, 900, 530, 490)),
            _block(
                _cell("Scheme Name", 800, 1500, 520, 480),
                _cell("Fund Manager", 2000, 2800, 520, 480),
            ),
            _block(_cell("Page 18 of 21", 500, 900, 510, 470)),
            # scheme line 2 (continuation) + fund-manager line 2
            _block(
                _cell("MANAGEMENT LIMITED SCHEME G - TIER I GS", 200, 900, 500, 460),
                _cell("LIMITED", 1000, 1400, 500, 460),
            ),
            _block(_cell("Portfolio Value ` 12,69,755.61 as on 31-05-2026", 239, 3000, 440, 400)),
        ]
        nps = cdsl_p._parse_nps(blocks)
        assert nps is not None
        assert len(nps.schemes) == 1
        s = nps.schemes[0]
        assert s.scheme == "NPS TRUST A/C HDFC PENSION FUND MANAGEMENT LIMITED SCHEME G - TIER I GS"
        assert s.fund_manager == "HDFC PENSION FUND MANAGEMENT LIMITED"
        assert s.asset_class == "G" and s.tier == "I"
        assert s.units == Decimal("45982.3138") and s.nav == Decimal("27.6140")
        # no page furniture leaked into the scheme name
        for junk in ("VINEET", "Central", "Page", "CONSOLIDATED", "Scheme Name"):
            assert junk not in s.scheme


class TestSharedSchemeCode:
    """#169: CDSL scheme codes are not unique per holding. The Growth and IDCW
    options of one fund (or two folios of it) can share a code, so neither the
    inferred ISIN nor the UCC may come from "the" entry for that code."""

    GROWTH = "Fictiva Flexi Cap Fund - Direct Plan - Growth"
    IDCW = "Fictiva Flexi Cap Fund - Direct Plan - IDCW"

    @staticmethod
    def _block(page, *cells):
        return Block(page, [Cell(x, x + 40, 500, 490, text, []) for x, text in cells])

    def _details(self, name, folio, isin, ucc):
        return [
            self._block(3, (20, f"Scheme Name : {name}"), (380, "Scheme Code : FF1")),
            self._block(3, (20, f"Folio No : {folio}")),
            self._block(3, (20, f"ISIN : {isin}"), (380, f"UCC : {ucc}")),
        ]

    def _parse(self, monkeypatch, details, rows):
        numbers = [
            (219, "DIRECT"),
            (269, "100.000"),
            (299, "25.0000"),
            (348, "2,000.00"),
            (398, "2,500.00"),
        ]
        blocks = [
            self._block(
                2, (20, "Mutual Fund Folios"), (140, "2 Folios"), (200, "2"), (300, "5,000.00")
            ),
            *details,
            self._block(3, (20, "MUTUAL FUND UNITS HELD AS ON 31-03-2026")),
            *[self._block(3, *cells, *numbers) for cells in rows],
        ]
        monkeypatch.setattr(cdsl_p.pageobj, "extract_atoms", lambda *a, **k: [])
        monkeypatch.setattr(cdsl_p.pageobj, "blocks_from_atoms", lambda atoms: blocks)
        monkeypatch.setattr(
            cdsl_p,
            "extract_nsdl_cdsl_investor",
            lambda *a, **k: InvestorInfo(name="Test", email="", address="", mobile=""),
        )
        return cdsl_p.parse_cdsl("unused.pdf", "")

    @pytest.mark.parametrize("growth_first", [True, False])
    def test_options_sharing_a_code_keep_their_own_isin_and_ucc(self, monkeypatch, growth_first):
        growth = self._details(self.GROWTH, "1234567890", "INFZ90K01FG9", "UCC001")
        idcw = self._details(self.IDCW, "1234567890", "INFZ90K01FI5", "UCC002")
        details = [*growth, *idcw] if growth_first else [*idcw, *growth]
        rows = [
            [(20, f"FF1 - {self.GROWTH}"), (167, "1234567890")],  # no ISIN cell
            [(20, f"FF1 - {self.IDCW}"), (112, "INFZ90K01FI5"), (167, "1234567890")],
        ]
        data = self._parse(monkeypatch, details, rows)
        got = {mf.name: (mf.isin, mf.ucc) for mf in data.accounts[0].mutual_funds}
        assert got == {
            f"FF1 - {self.GROWTH}": ("INFZ90K01FG9", "UCC001"),
            f"FF1 - {self.IDCW}": ("INFZ90K01FI5", "UCC002"),
        }
        # The inferred ISIN is reported, not silent.
        assert any("inferred INFZ90K01FG9" in w for w in data.parse_warnings)

    def test_ambiguous_shared_code_does_not_guess_from_the_statement(self, monkeypatch):
        # Two entries share the code and neither name matches the row exactly:
        # no statement entry is trusted, and with no ISIN database match the
        # row is not invented.
        monkeypatch.setattr(cdsl_p, "resolve_isin_by_amc_code", lambda code, name: None)
        details = [
            *self._details(self.GROWTH, "1234567890", "INFZ90K01FG9", "UCC001"),
            *self._details(self.IDCW, "1234567890", "INFZ90K01FI5", "UCC002"),
        ]
        rows = [[(20, "FF1 - Fictiva Flexi Cap Fund - Direct Plan"), (167, "1234567890")]]
        data = self._parse(monkeypatch, details, rows)
        assert data.accounts[0].mutual_funds == []

    def test_lone_entry_for_another_option_is_not_used(self, monkeypatch):
        # Only the IDCW option has a descriptive entry. Its name is similar to
        # the Growth row's, but it names a different option: the Growth row
        # gets neither its ISIN nor its UCC.
        monkeypatch.setattr(cdsl_p, "resolve_isin_by_amc_code", lambda code, name: None)
        details = self._details(self.IDCW, "1234567890", "INFZ90K01FI5", "UCC002")
        rows = [
            [(20, f"FF1 - {self.GROWTH}"), (167, "1234567890")],
            [(20, f"FF1 - {self.GROWTH}"), (112, "INFZ90K01FG9"), (167, "1234567890")],
        ]
        data = self._parse(monkeypatch, details, rows)
        got = [(mf.isin, mf.ucc) for mf in data.accounts[0].mutual_funds]
        assert got == [("INFZ90K01FG9", None)]
        assert not any("inferred" in w for w in data.parse_warnings)

    def test_lone_entry_must_print_the_rows_scheme_name(self, monkeypatch):
        # A statement entry is used only when it names the row's scheme. A
        # near-match is not guessed: the row is left out, with a warning.
        monkeypatch.setattr(cdsl_p, "resolve_isin_by_amc_code", lambda code, name: None)
        details = self._details(self.GROWTH, "1234567890", "INFZ90K01FG9", "UCC001")
        rows = [
            [
                (20, "FF1 - Fictiva Flexi Cap Fund - Direct Plan - Growth Option"),
                (167, "1234567890"),
            ]
        ]
        data = self._parse(monkeypatch, details, rows)
        assert data.accounts[0].mutual_funds == []
        assert any("FF1 printed no ISIN" in w and "left out" in w for w in data.parse_warnings)


class TestAmcCodeLookupLimits:
    """The ISIN database fallback returns an ISIN only when the match is clear."""

    @staticmethod
    def _db(path, rows):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                "CREATE TABLE scheme(id INTEGER PRIMARY KEY, name TEXT, isin TEXT, "
                "amfi_code TEXT, type TEXT, rta TEXT, rta_code TEXT, amc_code TEXT)"
            )
            conn.executemany(
                "INSERT INTO scheme(name, isin, amc_code) VALUES (?, ?, ?)",
                rows,
            )

    def test_name_without_the_option_is_not_guessed(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._db(
            db,
            [
                ("Fictiva Prima Fund - IDCW - Payout", "INFZ90K01PA1", "001"),
                ("Fictiva Prima Fund - IDCW - Reinvestment", "INFZ90K01RE2", "001"),
            ],
        )
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        assert cdsl_p.resolve_isin_by_amc_code("001", "Fictiva Prima Fund - IDCW") is None
        assert (
            cdsl_p.resolve_isin_by_amc_code("001", "Fictiva Prima Fund - IDCW - Payout")
            == "INFZ90K01PA1"
        )

    def test_code_shared_by_many_isins_is_not_resolved(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        rows = [(f"Fictiva Fund {i} - Growth", f"INFZ90K01X{i:02d}", "F") for i in range(6)]
        self._db(db, rows)
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        assert cdsl_p.resolve_isin_by_amc_code("F", "Fictiva Fund 3 - Growth") is None

    def test_weak_name_match_is_not_resolved(self, tmp_path, monkeypatch):
        db = tmp_path / "isin.db"
        self._db(db, [("Fictiva Liquid Fund - Growth", "INFZ90K01LQ6", "LQ")])
        monkeypatch.setenv("CASPARSER_ISIN_DB", str(db))
        assert cdsl_p.resolve_isin_by_amc_code("LQ", "Other House Equity Fund") is None


# ------------------------------------------------- older-template investor block


def _investor_atom(text: str, y_top: float) -> Atom:
    return Atom(10.0, 190.0, y_top, y_top - 10.0, text, "Helvetica", stream_seq=0)


def _page2(*lines: str) -> list:
    """Atoms for page 2 (index 1), top line first."""
    return [[], [_investor_atom(t, 700.0 - 20 * i) for i, t in enumerate(lines)]]


class TestCDSLInvestorBlockFallback:
    """Older CDSL/NSDL templates print no `CAS ID:` marker: depository
    header lines are followed directly by name + address + `PINCODE:`."""

    def test_older_template_without_marker(self):
        info = extract_nsdl_cdsl_investor(
            "unused.pdf",
            "pw",
            _atoms=_page2(
                "Central Depository Services (India) Limited",
                "Consolidated Account Statement",
                "Summary of Account Details",
                "JANE EXAMPLE",
                "1 Example Street",
                "Exampletown",
                "PINCODE: 560001",
                "DP Name : Example DP",
            ),
        )
        assert info.name == "JANE EXAMPLE"
        assert info.address == "1 Example Street\nExampletown\nPINCODE: 560001"
        assert info.email == "" and info.mobile == ""

    def test_marker_path_unchanged(self):
        info = extract_nsdl_cdsl_investor(
            "unused.pdf",
            "pw",
            _atoms=_page2(
                "CAS ID: 12345",
                "JANE EXAMPLE",
                "1 Example Street",
                "PINCODE: 110001",
            ),
        )
        assert info.name == "JANE EXAMPLE"
        assert info.address == "1 Example Street\nPINCODE: 110001"

    def test_header_only_block_raises(self):
        with pytest.raises(CASParseError):
            extract_nsdl_cdsl_investor(
                "unused.pdf",
                "pw",
                _atoms=_page2(
                    "Central Depository Services (India) Limited",
                    "Consolidated Account Statement",
                ),
            )

    def test_address_keeps_words_that_also_appear_in_the_header(self):
        info = extract_nsdl_cdsl_investor(
            "unused.pdf",
            "pw",
            _atoms=_page2(
                "A Wing, 25th Floor",
                "Consolidated Account Statement of Investments",
                "JOHN EWING",
                "B WING, 2 EXAMPLE STREET",
                "PINCODE: 400001",
            ),
        )
        assert info.name == "JOHN EWING"
        assert info.address == "B WING, 2 EXAMPLE STREET\nPINCODE: 400001"


class TestCDSLWithoutRoster:
    """Older CDSL templates have no page-2 account summary (#180)."""

    SECTION = [
        (2, (20, "DP Name : FICTIVA BROKING LTD BO ID : 1200000000000001")),
        (2, (20, "HOLDING STATEMENT AS ON 31-03-2017")),
        (
            2,
            (20, "INE000A01010"),
            (90, "FICTIVA LTD"),
            *[(200 + 40 * i, "0.000") for i in range(9)],
        ),
    ]

    @staticmethod
    def _parse(monkeypatch, *rows):
        blocks = [
            Block(page, [Cell(x, x + 40, 500, 490, text, []) for x, text in cells])
            for page, *cells in rows
        ]
        monkeypatch.setattr(cdsl_p.pageobj, "extract_atoms", lambda *a, **k: [])
        monkeypatch.setattr(cdsl_p.pageobj, "blocks_from_atoms", lambda atoms: blocks)
        monkeypatch.setattr(
            cdsl_p,
            "extract_nsdl_cdsl_investor",
            lambda *a, **k: InvestorInfo(name="Test", email="", address="", mobile=""),
        )
        monkeypatch.setattr(
            cdsl_p,
            "_parse_holdings_row",
            lambda b: (
                ("INE000A01010", "FICTIVA LTD", Decimal(10), Decimal(100), Decimal("1000.00"))
                if b.cells[0].text == "INE000A01010"
                else None
            ),
        )
        return cdsl_p.parse_cdsl("unused.pdf", "")

    FUND = (
        3,
        (20, "FF1 - Fictiva Flexi Cap Fund - Direct Plan - Growth"),
        (112, "INF000K01AB8"),
        (167, "1234567890"),
        (219, "DIRECT"),
        (269, "100.000"),
        (299, "25.0000"),
        (348, "2,000.00"),
        (398, "2,500.00"),
    )

    def test_accounts_are_created_from_their_sections(self, monkeypatch):
        data = self._parse(
            monkeypatch,
            (2, (20, "PRIYA EXAMPLE (PAN:ABCDE1234F)")),
            *self.SECTION,
            (3, (20, "MUTUAL FUND UNITS HELD AS ON 31-03-2017")),
            self.FUND,
        )
        demat, funds = data.accounts
        assert (demat.type, demat.name) == ("CDSL Demat Account", "FICTIVA BROKING LTD")
        assert (demat.dp_id, demat.client_id) == ("12000000", "00000001")
        assert (demat.folios, demat.balance) == (1, Decimal("1000.00"))
        assert [e.isin for e in demat.equities] == ["INE000A01010"]
        assert (funds.type, funds.folios, funds.balance) == (
            "Mutual Fund Folios",
            1,
            Decimal("2500.00"),
        )
        # A fund's folio is its own, never the demat client ID.
        assert [m.folio for m in funds.mutual_funds] == ["1234567890"]
        # Balances added up from the holdings can't confirm them.
        (warning,) = data.parse_warnings
        assert "No account summary was found" in warning

    def test_a_section_missing_from_the_roster_is_still_skipped(self, monkeypatch):
        summary = (
            2,
            (20, "CDSL Demat Account"),
            (120, "OTHER BROKING\nDP Id:12000000 Client Id:00000009"),
            (300, "0"),
            (400, "0.00"),
        )
        section = [(3, *cells) for _, *cells in self.SECTION]
        data = self._parse(monkeypatch, summary, *section)
        assert [(a.client_id, a.equities) for a in data.accounts] == [("00000009", [])]
        assert data.parse_warnings == []

    def test_cover_owners_populate_on_demand_accounts(self, monkeypatch):
        # No page-2 PAN owners (#180 follow-up): page 1 prints the holder
        # name, with no PAN anywhere, so on-demand accounts get a
        # name-only owner.
        data = self._parse(
            monkeypatch,
            (1, (20, "Name/Joint Name(s)"), (160, "PRIYA EXAMPLE")),
            *self.SECTION,
            (3, (20, "MUTUAL FUND UNITS HELD AS ON 31-03-2017")),
            self.FUND,
        )
        demat, funds = data.accounts
        assert [(o.name, o.PAN) for o in demat.owners] == [("PRIYA EXAMPLE", None)]
        assert [(o.name, o.PAN) for o in funds.owners] == [("PRIYA EXAMPLE", None)]

    def test_page2_pan_owners_take_precedence_over_cover(self, monkeypatch):
        data = self._parse(
            monkeypatch,
            (1, (20, "Name/Joint Name(s) : PRIYA EXAMPLE")),
            (2, (20, "PRIYA EXAMPLE (PAN:ABCDE1234F)")),
            *self.SECTION,
        )
        (demat,) = data.accounts
        assert [(o.name, o.PAN) for o in demat.owners] == [("PRIYA EXAMPLE", "ABCDE1234F")]

    def test_cover_owners_ignored_when_roster_present(self, monkeypatch):
        summary = (
            2,
            (20, "CDSL Demat Account"),
            (120, "OTHER BROKING\nDP Id:12000000 Client Id:00000009"),
            (300, "0"),
            (400, "0.00"),
        )
        data = self._parse(
            monkeypatch,
            (1, (20, "Name/Joint Name(s) : PRIYA EXAMPLE")),
            summary,
        )
        assert data.accounts[0].owners == []


class TestCoverOwners:
    """`_cover_owners`: page-1 `Name/Joint Name(s)` layouts."""

    def test_label_and_value_cells(self):
        blocks = [_block(_cell("Name/Joint Name(s)"), _cell("PRIYA EXAMPLE"), page=1)]
        owners = cdsl_p._cover_owners(blocks)
        assert [(o.name, o.PAN) for o in owners] == [("PRIYA EXAMPLE", None)]

    def test_single_cell_joint_names(self):
        blocks = [_block(_cell("Name/Joint Name(s) : PRIYA EXAMPLE & JOHN EXAMPLE"), page=1)]
        owners = cdsl_p._cover_owners(blocks)
        assert [(o.name, o.PAN) for o in owners] == [
            ("PRIYA EXAMPLE", None),
            ("JOHN EXAMPLE", None),
        ]

    def test_joint_holders_on_separate_lines(self):
        blocks = [
            _block(
                _cell("Name/Joint Name(s)"),
                _cell("PRIYA EXAMPLE\nJOHN EXAMPLE"),
                page=1,
            )
        ]
        owners = cdsl_p._cover_owners(blocks)
        assert [o.name for o in owners] == ["PRIYA EXAMPLE", "JOHN EXAMPLE"]

    def test_summary_table_name_column(self):
        # Real 2017 layout: the label heads the summary table's first
        # column, and the name sits below it in that column, in a later
        # block than the first account row.
        blocks = [
            _block(
                _cell("Name/Joint Name (s)", 61, 169, 662, 650),
                _cell("Portfolio Valuation (In Rupees)", 240, 400, 662, 650),
                _cell("View Statement", 455, 535, 662, 650),
                page=1,
            ),
            _block(
                _cell("CDSL Demat Accounts", 190, 305, 642, 630),
                _cell("31,680.96", 399, 447, 643, 631),
                page=1,
            ),
            _block(
                _cell("PRIYA EXAMPLE", 44, 160, 621, 609),
                _cell("NSDL Demat Accounts", 190, 306, 628, 616),
                _cell("Mutual Fund Folios", 190, 288, 613, 601),
                _cell("2,20,670.70", 390, 447, 614, 602),
                page=1,
            ),
        ]
        owners = cdsl_p._cover_owners(blocks)
        assert [(o.name, o.PAN) for o in owners] == [("PRIYA EXAMPLE", None)]

    def test_label_alone_value_in_next_block(self):
        blocks = [
            _block(_cell("Name/Joint Name(s)"), page=1),
            _block(_cell("PRIYA EXAMPLE"), page=1),
        ]
        owners = cdsl_p._cover_owners(blocks)
        assert [o.name for o in owners] == ["PRIYA EXAMPLE"]

    def test_pan_printed_after_name_is_kept(self):
        blocks = [_block(_cell("Name/Joint Name(s) : PRIYA EXAMPLE (PAN:ABCDE1234F)"), page=1)]
        owners = cdsl_p._cover_owners(blocks)
        assert [(o.name, o.PAN) for o in owners] == [("PRIYA EXAMPLE", "ABCDE1234F")]

    def test_absent_field_returns_nothing(self):
        blocks = [_block(_cell("Some other cover field"), page=1)]
        assert cdsl_p._cover_owners(blocks) == []
        # Only page 1 is scanned — the roster lives on page 2.
        blocks = [_block(_cell("Name/Joint Name(s) : PRIYA EXAMPLE"), page=2)]
        assert cdsl_p._cover_owners(blocks) == []
