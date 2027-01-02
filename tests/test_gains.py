import csv
import io
from datetime import date
from decimal import Decimal

import pytest

from casparser.analysis.gains import (
    CapitalGainsReport,
    FIFOUnits,
    Fund,
    FundType,
    GainEntry,
    GainEntry112A,
    GiftEntry,
    MergedTransaction,
    _consolidate_ae_112a,
    _fy_consolidates_ae,
    _fy_needs_transfer_col,
    _quarter_index,
    _transfer_flag,
    get_fund_type,
)
from casparser.analysis.utils import CII, get_fin_year
from casparser.enums import CASFileType, FileType, GainType, TransactionType
from casparser.exceptions import GainsError
from casparser.types import (
    CASData,
    Folio,
    InvestorInfo,
    Scheme,
    SchemeValuation,
    StatementPeriod,
    TransactionData,
)


def _cas_with_transactions(transactions, *, scheme_type="EQUITY", value="0"):
    """Build a minimal CASData wrapping a single scheme with the given
    transactions (zero opening balance) for CapitalGainsReport tests."""
    scheme = Scheme(
        scheme="Gift Test Fund - Direct Growth",
        rta_code="G123",
        rta="KFINTECH",
        type=scheme_type,
        isin="INF123456789",
        open=Decimal("0"),
        close=Decimal("0"),
        close_calculated=Decimal("0"),
        valuation=SchemeValuation(date="2026-03-31", nav=Decimal("10"), value=Decimal(value)),
        transactions=transactions,
    )
    folio = Folio(folio="12345", amc="Test Mutual Fund", schemes=[scheme])
    cas = CASData(
        statement_period=StatementPeriod(from_="2021-04-01", to="2026-03-31"),
        folios=[folio],
        investor_info=InvestorInfo(name="X", email="x@x", address="x", mobile="x"),
        cas_type=CASFileType.DETAILED,
        file_type=FileType.KFINTECH,
    )
    return CapitalGainsReport(cas)


class TestGainsClass:
    def test_cii(self):
        # Invalid FY
        with pytest.raises(ValueError):
            CII["2000-01"]
        with pytest.raises(KeyError):
            CII["FY2001-05"]

        # Tests
        assert abs(CII["FY2020-21"] / CII["FY2001-02"] - 3.01) <= 1e-3

        # Officially CBDT-notified values for the most recent years.
        assert CII["FY2023-24"] == 348
        assert CII["FY2024-25"] == 363
        assert CII["FY2025-26"] == 376
        assert CII["FY2026-27"] == 384

        # Checks for out-of-range FYs
        today = date.today()
        future_date = date(today.year + 3, today.month, today.day)
        assert CII["FY1990-91"] == 100
        assert CII[get_fin_year(future_date)] == CII[CII._max_year]

    def test_fund_type(self):
        transactions = [
            TransactionData(
                date="2020-01-01",
                description="Purchase",
                amount=10000.00,
                units=1000,
                nav=10,
                balance=1000.00,
                type=TransactionType.PURCHASE,
                dividend_rate=None,
            )
        ]
        assert get_fund_type(transactions) == FundType.UNKNOWN

        transactions.append(
            TransactionData(
                date="2020-01-01",
                description="Redemption",
                amount=-5100.00,
                units=-100,
                nav=11,
                balance=900.00,
                type=TransactionType.REDEMPTION,
                dividend_rate=None,
            ),
        )
        assert get_fund_type(transactions) == FundType.DEBT

        transactions.append(
            TransactionData(
                date="2020-02-01",
                description="***STT paid***",
                amount=0.26,
                units=None,
                nav=None,
                balance=None,
                type=TransactionType.STT_TAX,
                dividend_rate=None,
            )
        )
        assert get_fund_type(transactions) == FundType.EQUITY

    def test_gift_out_is_not_a_redemption(self):
        """An outgoing gift carries negative units but is not a taxable
        transfer for the donor — it must not flag the fund as having
        redemptions (FundType stays UNKNOWN) nor produce capital gains. (#134)"""
        transactions = [
            TransactionData(
                date="2022-01-01",
                description="Purchase",
                amount=Decimal("10000.00"),
                units=Decimal("1000.000"),
                nav=Decimal("10"),
                balance=Decimal("1000.000"),
                type=TransactionType.PURCHASE,
                dividend_rate=None,
            ),
            TransactionData(
                date="2025-11-14",
                description="Gifting of units-TO Folio No: 12345678901",
                amount=Decimal("-50000.00"),
                units=Decimal("-1000.000"),
                nav=Decimal("50"),
                balance=Decimal("0.000"),
                type=TransactionType.GIFT_OUT,
                dividend_rate=None,
            ),
        ]
        # No real redemption -> fund type cannot be inferred.
        assert get_fund_type(transactions) == FundType.UNKNOWN
        # FIFO must not record any disposal for the gift.
        fund = Fund("Gift Fund", "123", "INF123456789", "EQUITY")
        fifo = FIFOUnits(fund, transactions)
        assert fifo.gains == []

    def test_merge_transaction(self):
        dt = date(2000, 1, 1)
        mt = MergedTransaction(dt)

        mt.add(
            TransactionData(
                date=dt,
                description="Segregation",
                amount=None,
                units=Decimal("1000.000"),
                nav=None,
                balance=Decimal("1000.000"),
                type=TransactionType.SEGREGATION.value,
                dividend_rate=None,
            )
        )
        assert mt.sale_units == Decimal("0.00")
        assert mt.purchase_units == Decimal("1000.000")
        assert mt.nav == Decimal("0.00")
        assert mt.purchase == Decimal("0.00")
        assert mt.sale == Decimal("0.00")
        assert mt.tds == Decimal("0.00")

        mt.add(
            TransactionData(
                date=dt,
                description="***TDS on above***",
                amount=Decimal("1.25"),
                units=None,
                nav=None,
                balance=Decimal("1000.000"),
                type=TransactionType.TDS_TAX,
                dividend_rate=None,
            )
        )
        assert mt.tds == Decimal("1.25")

    def test_gains_error(self):
        test_fund = Fund("demo fund", "123", "INF123456789", "EQUITY")
        dt = date(2000, 1, 1)
        transactions = [
            TransactionData(
                date=dt,
                description="***Redemption***",
                amount=Decimal("-5000.00"),
                units=Decimal("-100.000"),
                nav=Decimal("50.000"),
                balance=Decimal("500.00"),
                type=TransactionType.REDEMPTION,
                dividend_rate=None,
            )
        ]
        with pytest.raises(GainsError):
            FIFOUnits(test_fund, transactions)

    def test_stamp_duty_split_lot_does_not_exceed_paid(self):
        """When a single purchase lot is consumed across multiple
        disposals, the sum of stamp duty allocated across those
        disposals must not exceed the original stamp paid.

        Regression guard for the FIFOUnits.sell bug where a
        partially-consumed lot was re-queued with the FULL original
        purchase_tax (instead of the unallocated remainder), causing
        the per-disposal proportional allocation to re-claim the
        same stamp on every subsequent disposal from the same lot.
        Worked example with this 3-way 100/100/100 split of a
        300-unit lot with ₹1.25 stamp:

        - Disposal 1: round(1.25 × 100/300, 2) = 0.42 (lot re-queued
          with remainder 0.83)
        - Disposal 2: round(0.83 × 100/200, 2) = 0.42 (lot re-queued
          with remainder 0.41)
        - Disposal 3: round(0.41 × 100/100, 2) = 0.41
        - Total claimed = 1.25 = exactly stamp paid ✓

        Under the pre-fix code the lot was re-queued with the full
        1.25 each time, producing a total of ~2.29 — an 84% over-
        claim that grows worse with split depth.
        """
        fund = Fund("Split-Lot Fund", "SL", "INF000SL0001", "EQUITY")
        purchase_dt = date(2020, 1, 1)
        transactions = [
            TransactionData(
                date=purchase_dt,
                description="Purchase",
                amount=Decimal("3000.00"),
                units=Decimal("300.000"),
                nav=Decimal("10.000"),
                balance=Decimal("300.000"),
                type=TransactionType.PURCHASE,
                dividend_rate=None,
            ),
            TransactionData(
                date=purchase_dt,
                description="*** Stamp Duty ***",
                amount=Decimal("1.25"),
                units=None,
                nav=None,
                balance=None,
                type=TransactionType.STAMP_DUTY_TAX,
                dividend_rate=None,
            ),
            # Three 100-unit redemptions on distinct dates (held > 1yr,
            # so they're LTCG; specific dates don't matter for the
            # stamp-allocation invariant).
            TransactionData(
                date=date(2022, 1, 1),
                description="Redemption",
                amount=Decimal("-2000.00"),
                units=Decimal("-100.000"),
                nav=Decimal("20.000"),
                balance=Decimal("200.000"),
                type=TransactionType.REDEMPTION,
                dividend_rate=None,
            ),
            TransactionData(
                date=date(2022, 2, 1),
                description="Redemption",
                amount=Decimal("-2000.00"),
                units=Decimal("-100.000"),
                nav=Decimal("20.000"),
                balance=Decimal("100.000"),
                type=TransactionType.REDEMPTION,
                dividend_rate=None,
            ),
            TransactionData(
                date=date(2022, 3, 1),
                description="Redemption",
                amount=Decimal("-2000.00"),
                units=Decimal("-100.000"),
                nav=Decimal("20.000"),
                balance=Decimal("0.000"),
                type=TransactionType.REDEMPTION,
                dividend_rate=None,
            ),
        ]
        fifo = FIFOUnits(fund, transactions)

        # Three disposals, three gain entries.
        assert len(fifo.gains) == 3

        total_stamp = sum((ge.stamp_duty for ge in fifo.gains), Decimal("0"))

        # Section 48 invariant: deductible transfer expense ≤ paid.
        assert total_stamp <= Decimal("1.25"), (
            f"Total stamp claimed ({total_stamp}) exceeds stamp paid (1.25); "
            f"per-disposal stamps were {[ge.stamp_duty for ge in fifo.gains]}"
        )
        # Stronger: with the remainder-aware re-queue the rounding
        # residual gets absorbed into the final disposal, so the
        # total equals the paid stamp exactly.
        assert total_stamp == Decimal("1.25")

    def test_failed_sip_payment_not_received_nets_to_zero(self):
        """A failed SIP (``Payment not received``) reverses both the
        units and the stamp duty on the same date. Modelled on a real
        CAMS DETAILED statement::

            SIP Purchase - Instalment 1/7        2,999.85   1.365  2,198.255
            *** Stamp Duty ***                        0.15
            SIP Purchase151/Payment not received  (2,999.85) (1.365) 2,198.255
            *** Stamp Duty ***                       (0.15)

        Two guarantees:

        - The reversal is classified ``REVERSAL`` (not ``REDEMPTION``),
          so net ``purchase_units`` for the date is 0 → no buy, no sell,
          and therefore **no phantom redemption** in the gains report.
        - The matching ``(0.15)`` stamp reversal nets the date's stamp
          duty to exactly 0, so **no stamp is ever claimed** for a
          purchase that never settled (a failed payment is not a §48
          transfer).
        """
        fund = Fund("Failed-SIP Fund", "FS", "INF000FS0001", "EQUITY")
        dt = date(2025, 9, 26)
        transactions = [
            TransactionData(
                date=dt,
                description="SIP Purchase - Instalment 1/7 - via myCAMS Online",
                amount=Decimal("2999.85"),
                units=Decimal("1.365"),
                nav=Decimal("2198.255"),
                balance=Decimal("3.843"),
                type=TransactionType.PURCHASE_SIP,
                dividend_rate=None,
            ),
            TransactionData(
                date=dt,
                description="*** Stamp Duty ***",
                amount=Decimal("0.15"),
                units=None,
                nav=None,
                balance=None,
                type=TransactionType.STAMP_DUTY_TAX,
                dividend_rate=None,
            ),
            TransactionData(
                date=dt,
                description=(
                    "SIP Purchase151/Payment not received from investor "
                    "Banker Physical - Instalment No 1"
                ),
                amount=Decimal("-2999.85"),
                units=Decimal("-1.365"),
                nav=Decimal("2198.255"),
                balance=Decimal("2.478"),
                type=TransactionType.REVERSAL,
                dividend_rate=None,
            ),
            TransactionData(
                date=dt,
                description="*** Stamp Duty ***",
                amount=Decimal("-0.15"),
                units=None,
                nav=None,
                balance=None,
                type=TransactionType.STAMP_DUTY_TAX,
                dividend_rate=None,
            ),
        ]
        fifo = FIFOUnits(fund, transactions)

        # Units and stamp both net to zero for the date.
        merged = fifo._merged_transactions[dt]
        assert merged.purchase_units == Decimal("0.000")
        assert merged.sale_units == Decimal("0")
        assert merged.stamp_duty == Decimal("0.00")

        # No phantom redemption, and nothing left in the FIFO queue.
        assert fifo.gains == []
        assert fifo.balance == Decimal("0")

        # No stamp duty claimed anywhere.
        total_stamp = sum((ge.stamp_duty for ge in fifo.gains), Decimal("0"))
        assert total_stamp == Decimal("0")


def _ltcg_entry(fy, fund, purchase_date, sale_date, units="100.000"):
    """Build a minimal LTCG GainEntry (EQUITY, held > 1yr) for the
    Schedule-112A tests. NAV lookup on the synthetic ISIN returns None,
    so fmv falls back to purchase_value."""
    return GainEntry(
        fy=fy,
        fund=fund,
        type="EQUITY",
        purchase_date=purchase_date,
        purchase_nav=Decimal("10.0"),
        purchase_value=Decimal("1000.00"),
        stamp_duty=Decimal("1.00"),
        sale_date=sale_date,
        sale_nav=Decimal("20.0"),
        sale_value=Decimal("2000.00"),
        stt=Decimal("2.00"),
        units=Decimal(units),
    )


def _report_with_gains(gains):
    """A CapitalGainsReport with `_gains` injected directly, bypassing
    the FIFO engine (exercised separately above)."""
    rep = CapitalGainsReport.__new__(CapitalGainsReport)
    rep._gains = gains
    rep.errors = []
    return rep


class TestSchedule112A:
    """Schedule 112A column-1b (23-Jul-2024 transfer split) compliance."""

    def test_transfer_flag(self):
        assert _transfer_flag(date(2024, 7, 22)) == "BE"
        assert _transfer_flag(date(2024, 7, 23)) == "AE"
        assert _transfer_flag(date(2024, 9, 1)) == "AE"
        assert _transfer_flag(date(2020, 1, 1)) == "BE"

    def test_fy_needs_transfer_col(self):
        # Column 1b exists only for FY2024-25 — the single year straddling
        # the 23-Jul-2024 rate change. FY2025-26 onward is one regime again.
        assert _fy_needs_transfer_col("FY2024-25") is True
        assert _fy_needs_transfer_col("FY2025-26") is False
        assert _fy_needs_transfer_col("FY2026-27") is False
        assert _fy_needs_transfer_col("FY2023-24") is False
        assert _fy_needs_transfer_col("FY2020-21") is False
        assert _fy_needs_transfer_col("") is False

    def test_fy_consolidates_ae(self):
        assert _fy_consolidates_ae("FY2025-26") is True
        assert _fy_consolidates_ae("FY2026-27") is True
        assert _fy_consolidates_ae("FY2024-25") is False
        assert _fy_consolidates_ae("FY2023-24") is False
        assert _fy_consolidates_ae("") is False

    def test_consolidate_ae_112a(self):
        def _ae(isin, sale, cost, stt, stamp):
            return GainEntry112A(
                "AE",
                "AE",
                isin,
                isin,
                Decimal("10"),
                Decimal("5"),
                Decimal(sale),
                Decimal(cost),
                Decimal(0),
                Decimal(0),
                Decimal(stt),
                Decimal(stamp),
            )

        be = GainEntry112A(
            "BE",
            "AE",
            "INF000A01001",
            "Grandfathered Fund",
            Decimal("5"),
            Decimal("100"),
            Decimal("500"),
            Decimal("300"),
            Decimal("80"),
            Decimal("400"),
            Decimal("1"),
            Decimal("2"),
        )
        rows = [
            be,
            _ae("INF000A01002", "1000", "800", "1", "3"),
            _ae("INF000A01003", "2000", "1500", "2", "4"),
        ]
        out = _consolidate_ae_112a(rows)
        assert len(out) == 2  # BE kept + one merged AE
        assert out[0] is be  # grandfathered row itemised, untouched
        m = out[1]
        assert m.acquired == "AE" and m.isin == "INNOTREQUIRD" and m.name == "CONSOLIDATED"
        assert m.units == Decimal(0) and m.sale_nav == Decimal(0)
        assert m.sale_value == Decimal("3000")  # 1000 + 2000
        assert m.purchase_value == Decimal("2300")  # 800 + 1500
        # cost of acquisition folds in stamp duty (s.55); STT excluded
        assert m.deductions == Decimal("2307")  # 2300 + (3+4) stamp
        assert m.balance == Decimal("693")  # 3000 - 2307

    def test_consolidate_ae_112a_no_ae_rows(self):
        be = GainEntry112A(
            "BE",
            "AE",
            "INF000A01001",
            "F",
            Decimal("5"),
            Decimal("100"),
            Decimal("500"),
            Decimal("300"),
            Decimal("80"),
            Decimal("400"),
            Decimal("1"),
            Decimal("2"),
        )
        assert _consolidate_ae_112a([be]) == [be]

    def test_ae_lots_split_across_cutoff(self):
        """An after-31-Jan-2018-acquired fund sold both before and on/after
        23-Jul-2024 within FY2024-25 yields TWO consolidated 112A rows —
        one per transfer flag — instead of one merged row."""
        fund = Fund("Equity Fund", "F1", "INF000A01001", "EQUITY")
        gains = [
            # acquired 2022 (1a=AE); sold 01-Jun-2024 (1b=BE)
            _ltcg_entry("FY2024-25", fund, date(2022, 1, 1), date(2024, 6, 1)),
            # acquired 2022 (1a=AE); sold 01-Sep-2024 (1b=AE)
            _ltcg_entry("FY2024-25", fund, date(2022, 2, 1), date(2024, 9, 1)),
        ]
        rows = _report_with_gains(gains).generate_112a("FY2024-25")
        assert len(rows) == 2
        by_transferred = {r.transferred: r for r in rows}
        assert set(by_transferred) == {"BE", "AE"}
        assert all(r.acquired == "AE" for r in rows)

    def test_grandfathered_lot_keeps_per_row_transfer_flag(self):
        """A before-31-Jan-2018 (grandfathered) lot stays a separate row
        and carries its own transfer flag."""
        fund = Fund("Equity Fund", "F1", "INF000A01001", "EQUITY")
        gains = [
            _ltcg_entry("FY2024-25", fund, date(2017, 1, 1), date(2024, 9, 1)),
        ]
        rows = _report_with_gains(gains).generate_112a("FY2024-25")
        assert len(rows) == 1
        assert rows[0].acquired == "BE"
        assert rows[0].transferred == "AE"

    def test_csv_includes_1b_column_for_fy2024_25(self):
        fund = Fund("Equity Fund", "F1", "INF000A01001", "EQUITY")
        gains = [_ltcg_entry("FY2024-25", fund, date(2022, 1, 1), date(2024, 9, 1))]
        csv_data = _report_with_gains(gains).generate_112a_csv_data("FY2024-25")
        header = csv_data.splitlines()[0]
        assert "Share/Unit Transferred(1b)" in header
        # 1b sits between 1a and ISIN.
        cols = header.split(",")
        assert cols[0] == "Share/Unit acquired(1a)"
        assert cols[1] == "Share/Unit Transferred(1b)"
        assert cols[2] == "ISIN Code(2)"
        # First data row's 1b value is populated.
        first_row = csv_data.splitlines()[1].split(",")
        assert first_row[1] == "AE"

    def test_csv_omits_1b_column_for_older_fy(self):
        fund = Fund("Equity Fund", "F1", "INF000A01001", "EQUITY")
        gains = [_ltcg_entry("FY2021-22", fund, date(2019, 1, 1), date(2021, 6, 1))]
        csv_data = _report_with_gains(gains).generate_112a_csv_data("FY2021-22")
        header = csv_data.splitlines()[0]
        assert "Transferred(1b)" not in header
        cols = header.split(",")
        assert cols[0] == "Share/Unit acquired(1a)"
        assert cols[1] == "ISIN Code(2)"

    def test_csv_fy2025_26_consolidated_ae_integers(self):
        """FY2025-26: all after-2018 lots collapse into one CONSOLIDATED row;
        only Full Value(6)/Cost(8)/Expenditure(12) carry values, amounts are
        whole rupees, and stamp duty is folded into the cost (col 8)."""
        f1 = Fund("Fund A", "A", "INF000A01001", "EQUITY")
        f2 = Fund("Fund B", "B", "INF000A01002", "EQUITY")
        gains = [
            _ltcg_entry("FY2025-26", f1, date(2022, 1, 1), date(2025, 6, 1)),
            _ltcg_entry("FY2025-26", f2, date(2023, 1, 1), date(2025, 7, 1)),
        ]
        csv_data = _report_with_gains(gains).generate_112a_csv_data("FY2025-26")
        assert "Transferred(1b)" not in csv_data.splitlines()[0]  # no 1b col
        data = csv_data.splitlines()[1:]
        assert len(data) == 1  # single consolidated row across both funds
        c = data[0].split(",")
        assert c[0] == "AE" and c[1] == "INNOTREQUIRD" and c[2] == "CONSOLIDATED"
        assert c[3] == "0" and c[4] == "0"  # units / sale-price unused for AE
        assert c[5] == "4000"  # Full Value(6) = 2000 + 2000 (gross, units*nav)
        assert c[6] == "2002"  # Cost w/o indexation(7) = higher of 8, 9 = 8
        assert c[7] == "2002"  # Cost(8) = (1000+1000) + (1+1) stamp duty
        assert c[8:11] == ["0"] * 3  # cols 9,10,11 N/A (grandfathering)
        assert c[11] == "0"  # Expenditure(12) — STT not deductible
        assert c[12] == "2002"  # Total deductions(13) = 7 + 12
        assert c[13] == "1998"  # Balance(14) = 6 - 13 = 4000 - 2002
        assert "." not in data[0]  # no decimals anywhere


def _entry(fy, ftype, purchase_date, sale_date):
    """Generic GainEntry for the quarterly-split tests: purchase 1000 + 1
    stamp, sale 2000. The fund type + hold length decide the category."""
    fund = Fund(f"{ftype} Fund", "X", "INF000X01001", ftype)
    return GainEntry(
        fy=fy,
        fund=fund,
        type=ftype,
        purchase_date=purchase_date,
        purchase_nav=Decimal("10.0"),
        purchase_value=Decimal("1000.00"),
        stamp_duty=Decimal("1.00"),
        sale_date=sale_date,
        sale_nav=Decimal("20.0"),
        sale_value=Decimal("2000.00"),
        stt=Decimal("2.00"),
        units=Decimal("100.000"),
    )


class TestQuarterlyGains:
    """Schedule CG Section F — realised gains split into the five advance-tax
    installment windows by date of transfer (drives the 234C calc)."""

    def test_quarter_index_boundaries(self):
        # Windows are inclusive of the closing date, in fiscal (Apr-Mar) order.
        assert _quarter_index(date(2025, 4, 1)) == 0  # start of FY
        assert _quarter_index(date(2025, 6, 15)) == 0
        assert _quarter_index(date(2025, 6, 16)) == 1
        assert _quarter_index(date(2025, 9, 15)) == 1
        assert _quarter_index(date(2025, 9, 16)) == 2
        assert _quarter_index(date(2025, 12, 15)) == 2
        assert _quarter_index(date(2025, 12, 16)) == 3
        assert _quarter_index(date(2026, 1, 31)) == 3  # Jan folds into Q4
        assert _quarter_index(date(2026, 3, 15)) == 3
        assert _quarter_index(date(2026, 3, 16)) == 4  # 16-31 Mar sliver
        assert _quarter_index(date(2026, 3, 31)) == 4

    def test_equity_ltcg_buckets_and_112a_reconciliation(self):
        f1 = Fund("Fund A", "A", "INF000A01001", "EQUITY")
        f2 = Fund("Fund B", "B", "INF000A01002", "EQUITY")
        gains = [
            _ltcg_entry("FY2025-26", f1, date(2022, 1, 1), date(2025, 5, 1)),  # Q1
            _ltcg_entry("FY2025-26", f2, date(2023, 1, 1), date(2026, 3, 20)),  # Q5
        ]
        rep = _report_with_gains(gains)
        buckets = rep.quarterly_gains("FY2025-26")
        # taxable per lot (AE) = 2000 - (1000 + 1 stamp) = 999
        assert buckets["Equity LTCG"][0] == Decimal("999.00")
        assert buckets["Equity LTCG"][4] == Decimal("999.00")
        assert buckets["Equity LTCG"][1] == Decimal("0")
        # The equity-LTCG total ties out to the Schedule 112A balance total.
        balance_total = sum(r.balance for r in rep.generate_112a("FY2025-26"))
        assert sum(buckets["Equity LTCG"]) == balance_total

    def test_categorises_equity_debt_ltcg_stcg(self):
        gains = [
            _entry("FY2025-26", "EQUITY", date(2025, 4, 1), date(2025, 8, 1)),  # eq STCG Q2
            _entry("FY2025-26", "DEBT", date(2024, 1, 1), date(2025, 6, 1)),  # debt STCG Q1
            _entry("FY2025-26", "DEBT", date(2020, 1, 1), date(2025, 10, 1)),  # debt LTCG Q3
        ]
        b = _report_with_gains(gains).quarterly_gains("FY2025-26")
        # STCG = sale - (purchase + stamp) = 2000 - 1001 = 999
        assert b["Equity STCG"][1] == Decimal("999.00")
        assert sum(b["Equity STCG"]) == Decimal("999.00")
        assert b["Debt STCG"][0] == Decimal("999.00")
        assert b["Debt LTCG"][2] > 0  # indexed-cost LTCG lands in Q3
        assert sum(b["Equity LTCG"]) == Decimal("0")

    def test_only_requested_fy_included(self):
        f = Fund("Fund A", "A", "INF000A01001", "EQUITY")
        gains = [
            _ltcg_entry("FY2024-25", f, date(2022, 1, 1), date(2024, 5, 1)),
            _ltcg_entry("FY2025-26", f, date(2022, 1, 1), date(2025, 5, 1)),
        ]
        b = _report_with_gains(gains).quarterly_gains("FY2025-26")
        assert sum(sum(qs) for qs in b.values()) == Decimal("999.00")

    def test_equity_inferred_from_transactions(self):
        """A scheme without a known type is equity if STT was paid. It must be
        reported as equity here too, not only in the gains themselves."""

        def txn(day, description, amount, units, nav, txn_type):
            return TransactionData(
                date=day,
                description=description,
                amount=Decimal(amount),
                units=units and Decimal(units),
                nav=nav and Decimal(nav),
                balance=None,
                type=txn_type,
                dividend_rate=None,
            )

        sale_date = date(2025, 5, 1)
        rep = _cas_with_transactions(
            [
                txn(date(2022, 1, 1), "Purchase", 1000, 100, 10, TransactionType.PURCHASE),
                txn(sale_date, "Redemption", -2000, -100, 20, TransactionType.REDEMPTION),
                txn(sale_date, "STT Paid", 1, None, None, TransactionType.STT_TAX),
            ],
            scheme_type="N/A",
        )

        assert rep.gains[0].type == "EQUITY"
        rows = rep.generate_112a("FY2025-26")
        assert [row.balance for row in rows] == [Decimal(1000)]
        buckets = rep.quarterly_gains("FY2025-26")
        assert sum(buckets["Equity LTCG"]) == Decimal(1000)
        assert sum(buckets["Debt LTCG"]) == 0


class TestStampDutyInCostOfAcquisition:
    """Purchase-side stamp duty is part of the cost of acquisition.

    Both CAMS and KFin capital-gains statements report cost "inclusive
    of stamp duty"; omitting it over-states the realised gain by the
    stamp amount. See gains.GainEntry.acquisition_value.
    """

    def _entry(self):
        # purchase 1000.00 + stamp 1.00, sale 2000.00, held > 1yr (LTCG).
        fund = Fund("Equity Fund", "F1", "INF000A01001", "EQUITY")
        return _ltcg_entry("FY2024-25", fund, date(2022, 1, 1), date(2024, 9, 1))

    def test_gain_is_net_of_purchase_stamp_duty(self):
        ge = self._entry()
        # cost = purchase_value + stamp_duty = 1001; gain = 2000 - 1001.
        assert ge.acquisition_value == Decimal("1001.00")
        assert ge.gain == Decimal("999.00")
        assert ge.ltcg == Decimal("999.00")

    def test_coa_includes_stamp_duty(self):
        ge = self._entry()
        # AE-acquired equity: coa is the stamp-inclusive cost.
        assert ge.coa == Decimal("1001.00")
        assert ge.ltcg_taxable == Decimal("999.00")

    def test_112a_balance_includes_stamp_excludes_stt(self):
        """Schedule 112A: stamp duty folded into cost of acquisition,
        STT not deducted (it is not an allowable transfer expense)."""
        rows = _report_with_gains([self._entry()]).generate_112a("FY2024-25")
        assert len(rows) == 1
        row = rows[0]
        assert row.actual_coa == Decimal("1001.00")  # 1000 + 1 stamp
        assert row.expenditure == Decimal("0.00")  # STT excluded
        assert row.deductions == Decimal("1001.00")
        assert row.balance == Decimal("999.00")


class TestGifts:
    """Inter-folio gift transfers — disclosed informationally, never
    folded into capital gains. (issue #134)"""

    def _purchase(self):
        return TransactionData(
            date="2022-01-01",
            description="Purchase",
            amount=Decimal("10000.00"),
            units=Decimal("1000.000"),
            nav=Decimal("10"),
            balance=Decimal("1000.000"),
            type=TransactionType.PURCHASE,
            dividend_rate=None,
        )

    def _gift_out(self):
        return TransactionData(
            date="2025-11-14",
            description="Gifting of units-TO Folio No: 12345678901",
            amount=Decimal("-50000.00"),
            units=Decimal("-1000.000"),
            nav=Decimal("50"),
            balance=Decimal("0.000"),
            type=TransactionType.GIFT_OUT,
            dividend_rate=None,
            gift_folio="12345678901",
        )

    def test_gift_entry_from_transaction(self):
        fund = Fund("F", "12345", "INF123456789", "EQUITY")
        out = GiftEntry.from_transaction(fund, self._gift_out())
        assert out.direction == "OUT"
        # counterparty_folio is carried from the parsed transaction field.
        assert out.counterparty_folio == "12345678901"
        assert out.date == date(2025, 11, 14)
        assert out.fy == "FY2025-26"
        # Incoming direction.
        gift_in = TransactionData(
            date="2025-11-14",
            description="Gifting of units - From Folio No.87654321",
            amount=Decimal("50000.00"),
            units=Decimal("1000.000"),
            nav=Decimal("50"),
            balance=Decimal("1000.000"),
            type=TransactionType.GIFT_IN,
            dividend_rate=None,
            gift_folio="87654321",
        )
        ein = GiftEntry.from_transaction(fund, gift_in)
        assert ein.direction == "IN"
        assert ein.counterparty_folio == "87654321"

    def test_gift_out_disclosed_not_in_gains(self):
        report = _cas_with_transactions([self._purchase(), self._gift_out()])
        assert report.has_gifts() is True
        assert len(report.gifts) == 1
        assert report.gifts[0].direction == "OUT"
        # A pure gift-out produces no realised gain and no error.
        assert report.has_gains() is False
        assert report.has_error() is False
        assert "Direction" in report.get_gifts_csv_data()

    def test_recipient_resale_warns_and_excludes(self):
        """Gifted-in units later redeemed: FIFO can't price them (donor's
        basis is elsewhere), so the scheme is excluded with a specific,
        gift-aware message — never the generic FIFO mismatch."""
        gift_in = TransactionData(
            date="2024-01-01",
            description="Gifting of units-FROM Folio No: 12345678901",
            amount=Decimal("50000.00"),
            units=Decimal("1000.000"),
            nav=Decimal("50"),
            balance=Decimal("1000.000"),
            type=TransactionType.GIFT_IN,
            dividend_rate=None,
        )
        redemption = TransactionData(
            date="2025-06-01",
            description="Redemption",
            amount=Decimal("-60000.00"),
            units=Decimal("-1000.000"),
            nav=Decimal("60"),
            balance=Decimal("0.000"),
            type=TransactionType.REDEMPTION,
            dividend_rate=None,
        )
        report = _cas_with_transactions([gift_in, redemption])
        assert report.has_error() is True
        assert len(report.errors) == 1
        _, msg = report.errors[0]
        assert "gifted-in units" in msg
        assert "donor" in msg
        # The gift itself is still disclosed.
        assert report.has_gifts() is True


def _txn(dt, description, amount, units, nav, txn_type):
    return TransactionData(
        date=dt,
        description=description,
        amount=None if amount is None else Decimal(amount),
        units=Decimal(units),
        nav=None if nav is None else Decimal(nav),
        balance=None,
        type=txn_type,
        dividend_rate=None,
    )


class TestUnitsWithoutPurchase:
    """Bonus units, transmission and restored redemptions. (issue #153)"""

    fund = Fund("F", "12345", "INF123456789", "EQUITY")

    def test_bonus_units_are_a_free_lot(self):
        """A bonus row has no amount, and used to be dropped, so selling
        the bonus units ran FIFO dry. They are a nil-cost lot dated on the
        allotment, apart from a purchase on the same day."""
        transactions = [
            _txn(date(2022, 1, 3), "Purchase", "1000.00", "100", "10", TransactionType.PURCHASE),
            _txn(
                date(2023, 1, 2), "SIP Purchase", "600.00", "50", "12", TransactionType.PURCHASE_SIP
            ),
            _txn(date(2023, 1, 2), "Bonus", None, "10", None, TransactionType.BONUS),
            _txn(
                date(2024, 6, 3), "Redemption", "-2400.00", "-160", "15", TransactionType.REDEMPTION
            ),
        ]
        fifo = FIFOUnits(self.fund, transactions)
        lots = [(g.purchase_date, g.units, g.purchase_value) for g in fifo.gains]
        assert lots == [
            (date(2022, 1, 3), Decimal("100"), Decimal("1000.00")),
            (date(2023, 1, 2), Decimal("50"), Decimal("600.00")),
            (date(2023, 1, 2), Decimal("10"), Decimal("0.00")),
        ]
        assert fifo.balance == Decimal("0")
        report = _cas_with_transactions(transactions)
        assert report.has_error() is False

    @pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 2, 1, 0), (0, 3, 2, 1)])
    def test_restored_redemption_undoes_the_sale(self, order):
        """KFin's Franklin wound-up schemes: units extinguished and later
        restored by a matching "-Reversed" row. Neither row is a transfer,
        so the final payout sells the original lot."""
        transactions = [
            _txn(date(2020, 6, 1), "Purchase", "1000.00", "100", "10", TransactionType.PURCHASE),
            _txn(
                date(2021, 2, 15),
                "Payment - Units Extinguished",
                "-600.00",
                "-50",
                "12",
                TransactionType.REDEMPTION,
            ),
            _txn(
                date(2021, 3, 1),
                "Payment - Units Extinguished-Reversed",
                "600.00",
                "50",
                "12",
                TransactionType.REVERSAL,
            ),
            _txn(
                date(2022, 4, 1),
                "Payment - Units Extinguished",
                "-1500.00",
                "-100",
                "15",
                TransactionType.REDEMPTION,
            ),
        ]
        fifo = FIFOUnits(self.fund, [transactions[i] for i in order])
        assert [(g.purchase_date, g.sale_date, g.units) for g in fifo.gains] == [
            (date(2020, 6, 1), date(2022, 4, 1), Decimal("100")),
        ]

    @pytest.mark.parametrize("reversal_count", [1, 2])
    def test_reversal_pairs_each_latest_earlier_sale_once(self, reversal_count):
        purchase = _txn(date(2020, 6, 1), "Purchase", "2000", "200", "10", TransactionType.PURCHASE)
        sales = [
            _txn(dt, "Redemption", "-600", "-50", "12", TransactionType.REDEMPTION)
            for dt in (date(2021, 1, 1), date(2021, 2, 1), date(2022, 1, 1))
        ]
        reversals = [
            _txn(date(2021, 3, 1), "Reversed", "600", "50", "12", TransactionType.REVERSAL)
            for _ in range(reversal_count)
        ]
        fifo = FIFOUnits(self.fund, [purchase, sales[2], *reversals, sales[0], sales[1]])
        expected_dates = [date(2021, 1, 1), date(2022, 1, 1)][reversal_count - 1 :]
        assert [g.sale_date for g in fifo.gains] == expected_dates
        assert all(g.purchase_date == purchase.date and g.units == 50 for g in fifo.gains)
        assert fifo.balance == 200 - 50 * len(expected_dates)

    @pytest.mark.parametrize("amounts", [(None, None), ("0", "0"), (None, "0"), ("0", None)])
    @pytest.mark.parametrize("reversal_date", [date(2023, 1, 2), date(2023, 1, 3)])
    def test_bonus_reversal_preserves_paid_lot(self, amounts, reversal_date):
        purchase = _txn(date(2023, 1, 2), "Purchase", "600", "50", "12", TransactionType.PURCHASE)
        bonus = _txn(date(2023, 1, 2), "Bonus", amounts[0], "10", None, TransactionType.BONUS)
        reversal = _txn(
            reversal_date, "Bonus Reversal", amounts[1], "-10", "0", TransactionType.REVERSAL
        )
        fifo = FIFOUnits(self.fund, [bonus, reversal, purchase])
        assert list(fifo.transactions) == [(purchase.date, Decimal("50"), Decimal("12"), 0)]
        assert fifo.balance == 50
        assert fifo.invested == 600
        assert fifo.gains == []

    @pytest.mark.parametrize("amount", [None, "0"])
    @pytest.mark.parametrize("units", [("10",), ("3", "7")])
    def test_partial_or_aggregated_bonus_reversal_excludes_scheme(self, amount, units):
        transactions = [
            _txn(date(2023, 1, 2), "Bonus", amount, u, None, TransactionType.BONUS) for u in units
        ]
        transactions.append(
            _txn(
                date(2023, 1, 2),
                "Bonus Reversal",
                amount,
                "-5" if len(units) == 1 else "-10",
                None,
                TransactionType.REVERSAL,
            )
        )
        report = _cas_with_transactions(transactions)
        assert report.has_gains() is False
        assert len(report.errors) == 1
        assert "bonus reversal" in report.errors[0][1].lower()

    def test_unpaired_reversal_stays_a_purchase(self):
        """Without an earlier sale of the same units and amount, the
        restored units stay a lot dated on the reversal, as before."""
        transactions = [
            _txn(
                date(2021, 3, 1), "Units Reversed", "600.00", "50", "12", TransactionType.REVERSAL
            ),
            _txn(
                date(2022, 4, 1), "Redemption", "-750.00", "-50", "15", TransactionType.REDEMPTION
            ),
        ]
        fifo = FIFOUnits(self.fund, transactions)
        assert [(g.purchase_date, g.purchase_value) for g in fifo.gains] == [
            (date(2021, 3, 1), Decimal("600.00")),
        ]

    def test_transmission_in_resale_warns_and_excludes(self):
        """Transmitted units keep the previous holder's cost and dates, so
        FIFO can't price their sale; the error says why."""
        report = _cas_with_transactions(
            [
                _txn(
                    date(2024, 1, 1),
                    "Purchase Transmission In From F. No. 123456789012 On 01/01/2024",
                    "2000.00",
                    "100",
                    "20",
                    TransactionType.TRANSMISSION_IN,
                ),
                _txn(
                    date(2025, 6, 2),
                    "Redemption",
                    "-2500.00",
                    "-100",
                    "25",
                    TransactionType.REDEMPTION,
                ),
            ]
        )
        assert report.has_gains() is False
        assert len(report.errors) == 1
        _, msg = report.errors[0]
        assert "transmitted units" in msg
        assert "previous holder" in msg

    def test_transmission_out_is_not_a_redemption(self):
        transactions = [
            _txn(date(2022, 1, 3), "Purchase", "1000.00", "100", "10", TransactionType.PURCHASE),
            _txn(
                date(2025, 6, 2),
                "Transmission Out",
                "-2500.00",
                "-100",
                "25",
                TransactionType.TRANSMISSION_OUT,
            ),
        ]
        assert get_fund_type(transactions) == FundType.UNKNOWN
        with pytest.raises(GainsError, match="transmission"):
            FIFOUnits(self.fund, transactions)
        report = _cas_with_transactions(transactions)
        assert report.has_gains() is False
        assert report.invested_amount == 0
        assert report.current_value == 0
        assert len(report.errors) == 1
        assert "transmitted-out" in report.errors[0][1]

    def test_transmission_in_without_sale_excludes_scheme_totals(self):
        report = _cas_with_transactions(
            [
                _txn(
                    date(2024, 1, 1),
                    "Transmission In",
                    "2000",
                    "100",
                    "20",
                    TransactionType.TRANSMISSION_IN,
                ),
            ],
            value="2500",
        )
        assert report.has_gains() is False
        assert report.invested_amount == 0
        assert report.current_value == 0
        assert len(report.errors) == 1
        assert "previous holder" in report.errors[0][1]

    def test_transmission_out_with_redemption_excludes_scheme(self):
        report = _cas_with_transactions(
            [
                _txn(date(2020, 1, 1), "Purchase", "1000", "100", "10", TransactionType.PURCHASE),
                _txn(date(2021, 1, 1), "Purchase", "2000", "100", "20", TransactionType.PURCHASE),
                _txn(
                    date(2022, 1, 1),
                    "Transmission Out",
                    "-2500",
                    "-100",
                    "25",
                    TransactionType.TRANSMISSION_OUT,
                ),
                _txn(
                    date(2023, 1, 1),
                    "Redemption",
                    "-3000",
                    "-100",
                    "30",
                    TransactionType.REDEMPTION,
                ),
            ]
        )
        assert report.has_gains() is False
        assert len(report.errors) == 1
        assert "transmitted-out" in report.errors[0][1]


class TestPurchaseReversal:
    """Negative reversals dated on or after their purchase. (issue #158)"""

    fund = Fund("F", "12345", "INF123456789", "EQUITY")

    @pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 2, 1, 0), (0, 3, 2, 1)])
    def test_later_reversal_undoes_earlier_purchase(self, order):
        """A later dishonoured SIP cancels the earlier instalment rather
        than leaving a phantom lot that shifts STCG into LTCG."""
        transactions = [
            _txn(
                date(2024, 1, 10),
                "SIP Purchase - Instalment 1",
                "1000.00",
                "100.000",
                "10.00",
                TransactionType.PURCHASE_SIP,
            ),
            _txn(
                date(2024, 1, 15),
                "SIP Purchase - Cheque Dishonoured - Instalment 1",
                "-1000.00",
                "-100.000",
                "10.00",
                TransactionType.REVERSAL,
            ),
            _txn(
                date(2024, 8, 10),
                "SIP Purchase - Instalment 2",
                "1200.00",
                "100.000",
                "12.00",
                TransactionType.PURCHASE_SIP,
            ),
            _txn(
                date(2025, 3, 10),
                "Redemption",
                "-1500.00",
                "-100.000",
                "15.00",
                TransactionType.REDEMPTION,
            ),
        ]
        ordered = [transactions[i] for i in order]
        fifo = FIFOUnits(self.fund, ordered)
        assert len(fifo.gains) == 1
        gain = fifo.gains[0]
        assert gain.purchase_date == date(2024, 8, 10)
        assert gain.sale_date == date(2025, 3, 10)
        assert gain.units == Decimal("100.000")
        assert gain.gain_type == GainType.STCG
        assert gain.stcg == Decimal("300.00")
        assert gain.ltcg == Decimal("0.00")
        assert fifo.balance == Decimal("0")
        assert _cas_with_transactions(ordered).has_error() is False

    @pytest.mark.parametrize("reversal_count", [1, 2])
    def test_reversal_pairs_each_latest_earlier_purchase_once(self, reversal_count):
        purchases = [
            _txn(dt, "SIP Purchase", "500", "50", "10", TransactionType.PURCHASE_SIP)
            for dt in (date(2024, 1, 1), date(2024, 2, 1), date(2024, 8, 1))
        ]
        reversals = [
            _txn(date(2024, 3, 1), "Dishonoured", "-500", "-50", "10", TransactionType.REVERSAL)
            for _ in range(reversal_count)
        ]
        fifo = FIFOUnits(self.fund, [purchases[2], *reversals, purchases[0], purchases[1]])
        expected_dates = [date(2024, 1, 1), date(2024, 8, 1)][reversal_count - 1 :]
        assert [lot[0] for lot in fifo.transactions] == expected_dates
        assert fifo.balance == 50 * len(expected_dates)

    @pytest.mark.parametrize(
        "txn_type",
        [
            TransactionType.PURCHASE,
            TransactionType.PURCHASE_SIP,
            TransactionType.DIVIDEND_REINVEST,
            TransactionType.SWITCH_IN,
            TransactionType.SWITCH_IN_MERGER,
        ],
    )
    def test_later_reversal_pairs_all_purchase_types(self, txn_type):
        buy = _txn(date(2024, 1, 10), "Buy", "1000", "100", "10", txn_type)
        rev = _txn(date(2024, 1, 15), "Rev", "-1000", "-100", "10", TransactionType.REVERSAL)
        fifo = FIFOUnits(self.fund, [rev, buy])
        assert list(fifo.transactions) == []
        assert fifo.balance == Decimal("0")

    def test_same_date_reversal_ignores_input_order(self):
        buy = _txn(date(2024, 1, 10), "Buy", "1000", "100", "10", TransactionType.PURCHASE)
        rev = _txn(date(2024, 1, 10), "Rev", "-1000", "-100", "10", TransactionType.REVERSAL)
        assert FIFOUnits(self.fund, [rev, buy]).balance == Decimal("0")

        sell = _txn(date(2024, 2, 10), "Sell", "-1200", "-100", "12", TransactionType.REDEMPTION)
        srev = _txn(date(2024, 2, 10), "Rev", "1200", "100", "12", TransactionType.REVERSAL)
        fifo = FIFOUnits(self.fund, [buy, srev, sell])
        assert fifo.gains == []
        assert [lot[0] for lot in fifo.transactions] == [date(2024, 1, 10)]
        assert fifo.balance == Decimal("100")

    def test_later_reversal_preserves_other_purchase_on_reversal_date(self):
        first = _txn(date(2024, 1, 10), "SIP 1", "1000", "100", "10", TransactionType.PURCHASE_SIP)
        second = _txn(date(2024, 1, 15), "SIP 2", "1200", "100", "12", TransactionType.PURCHASE_SIP)
        rev = _txn(date(2024, 1, 15), "Rev", "-1000", "-100", "10", TransactionType.REVERSAL)
        fifo = FIFOUnits(self.fund, [first, second, rev])
        assert list(fifo.transactions) == [(date(2024, 1, 15), Decimal("100"), Decimal("12"), 0)]
        assert fifo.balance == Decimal("100")

    def test_unpaired_or_bonus_conflicting_reversal(self):
        buy = _txn(date(2024, 1, 10), "Buy", "1000", "100", "10", TransactionType.PURCHASE)
        bonus = _txn(date(2024, 1, 12), "Bonus", None, "100", None, TransactionType.BONUS)
        partial = _txn(date(2024, 1, 15), "Rev", "-500", "-50", "10", TransactionType.REVERSAL)
        fifo = FIFOUnits(self.fund, [buy, partial])
        assert fifo.balance == Decimal("100")
        assert fifo.invested == Decimal("1000")

        match = _txn(date(2024, 1, 15), "Rev", "-1000", "-100", "10", TransactionType.REVERSAL)
        fifo = FIFOUnits(self.fund, [buy, bonus, match])
        assert list(fifo.transactions) == [(date(2024, 1, 12), Decimal("100"), Decimal("0"), 0)]
        assert fifo.balance == Decimal("100")


class TestDetailedGainsCSV:
    """Columns of the detailed gains csv. (issue #109)"""

    def test_nav_and_folio_are_the_last_columns(self):
        buy = _txn(date(2024, 1, 10), "Purchase", "1000", "100", "10", TransactionType.PURCHASE)
        sell = _txn(date(2024, 8, 10), "Sale", "-1500", "-100", "15", TransactionType.REDEMPTION)
        report = _cas_with_transactions([buy, sell])

        header, row = csv.reader(io.StringIO(report.get_gains_csv_data()))

        assert header[-4:] == ["STCG", "Purchase NAV", "Sale NAV", "Folio"]
        assert row[-3:] == ["10", "15", "12345"]
