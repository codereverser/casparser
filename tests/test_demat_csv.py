"""CSV export for demat (NSDL/CDSL) statements — `cas2csv` /
`cas2csv_summary` must handle `NSDLCASData`, not just `CASData`."""

from __future__ import annotations

import csv
import io
from decimal import Decimal

from casparser.parsers.utils import cas2csv, cas2csv_summary
from casparser.types import (
    DematAccount,
    Equity,
    FileType,
    InvestorInfo,
    MutualFund,
    NSDLCASData,
    StatementPeriod,
)


def _demat_data() -> NSDLCASData:
    return NSDLCASData(
        accounts=[
            DematAccount(
                name="Example Broker",
                type="CDSL Demat Account",
                dp_id="12345600",
                client_id="12345678",
                folios=2,
                balance=Decimal("1500.00"),
                owners=[],
                equities=[
                    Equity(
                        isin="INE000X00X00",
                        num_shares=Decimal("5"),
                        price=Decimal("100"),
                        value=Decimal("500.00"),
                    )
                ],
                mutual_funds=[
                    MutualFund(
                        name="Example Fund - Growth",
                        isin="INF000X01X01",
                        balance=Decimal("10"),
                        nav=Decimal("100"),
                        value=Decimal("1000.00"),
                        folio="12345678",
                    )
                ],
                bonds=[],
            )
        ],
        statement_period=StatementPeriod(**{"from": "01-Jan-2026", "to": "31-Jan-2026"}),
        investor_info=InvestorInfo(name="Jane Example", email="", address="", mobile=""),
        file_type=FileType.CDSL,
    )


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


class TestDematCsv:
    def test_detailed_csv_rows(self):
        rows = _rows(cas2csv(_demat_data()))
        assert len(rows) == 2
        assert [r["type"] for r in rows] == ["BALANCE", "BALANCE"]
        mf, eq = rows
        assert mf["scheme"] == "Example Fund - Growth"
        assert mf["isin"] == "INF000X01X01"
        assert mf["amc"] == "Example Broker"  # no AMC on the holding: account name
        assert mf["folio"] == "12345678"
        assert mf["amount"] == "1000.00" and mf["units"] == "10"
        assert mf["date"] == "31-Jan-2026"
        assert eq["isin"] == "INE000X00X00"
        assert eq["folio"] == "12345678"

    def test_summary_csv_rows(self):
        rows = _rows(cas2csv_summary(_demat_data()))
        assert len(rows) == 2
        mf = rows[0]
        assert mf["scheme"] == "Example Fund - Growth"
        assert mf["close"] == "10" and mf["value"] == "1000.00"
        assert mf["transactions"] == "0"
        assert mf["date"] == "31-Jan-2026"

    def test_empty_accounts_header_only(self):
        data = _demat_data()
        data.accounts = []
        assert _rows(cas2csv(data)) == []
        assert _rows(cas2csv_summary(data)) == []
