"""Holdings CSV for demat (NSDL/CDSL) statements."""

from __future__ import annotations

import csv
import io
from decimal import Decimal

from casparser.parsers.utils import cas2csv_holdings
from casparser.types import (
    Bond,
    DematAccount,
    Equity,
    FileType,
    InvestorInfo,
    MutualFund,
    NPSAccount,
    NPSScheme,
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
                        name="Example,\nLtd",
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
                        amfi="100001",
                        folio="555/01",
                        total_cost=Decimal("900.00"),
                        pnl=Decimal("100.00"),
                    ),
                    MutualFund(
                        name="Example ETF",
                        isin="INF000X01X02",
                        balance=Decimal("2"),
                        nav=Decimal("50"),
                        value=Decimal("100.00"),
                    ),
                ],
                bonds=[
                    Bond(
                        name="Priced Bond",
                        isin="INE000X07X01",
                        num_bonds=Decimal("3"),
                        market_price=Decimal("1010"),
                        value=Decimal("3030.00"),
                    ),
                    Bond(
                        name="Face Value Bond",
                        isin="INE000X07X02",
                        num_bonds=Decimal("1"),
                        face_value=Decimal("1000"),
                        value=Decimal("1000.00"),
                    ),
                ],
            )
        ],
        nps=NPSAccount(
            pran="XXXX1234",
            nps_sp="PROT",
            value=Decimal("250.00"),
            schemes=[
                NPSScheme(
                    scheme="Example Pension Scheme E - Tier I",
                    units=Decimal("10"),
                    nav=Decimal("25"),
                    value=Decimal("250.00"),
                )
            ],
        ),
        statement_period=StatementPeriod(**{"from": "01-Jan-2026", "to": "31-Jan-2026"}),
        investor_info=InvestorInfo(name="Jane Example", email="", address="", mobile=""),
        file_type=FileType.CDSL,
    )


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


class TestDematCsv:
    def test_header(self):
        assert cas2csv_holdings(_demat_data()).splitlines()[0] == (
            "account_type,account_name,dp_id,client_id,kind,name,isin,amfi,folio,"
            "units,price,value,cost,pnl,date"
        )

    def test_every_holding_has_a_row(self):
        rows = _rows(cas2csv_holdings(_demat_data()))
        assert [(r["kind"], r["name"]) for r in rows] == [
            ("equity", "Example, Ltd"),
            ("mutual_fund", "Example Fund - Growth"),
            ("mutual_fund", "Example ETF"),
            ("bond", "Priced Bond"),
            ("bond", "Face Value Bond"),
            ("nps", "Example Pension Scheme E - Tier I"),
        ]
        assert sum(Decimal(r["value"]) for r in rows) == Decimal("5880.00")
        assert {r["date"] for r in rows} == {"31-Jan-2026"}

    def test_fund_row(self):
        fund = _rows(cas2csv_holdings(_demat_data()))[1]
        assert fund == {
            "account_type": "CDSL Demat Account",
            "account_name": "Example Broker",
            "dp_id": "12345600",
            "client_id": "12345678",
            "kind": "mutual_fund",
            "name": "Example Fund - Growth",
            "isin": "INF000X01X01",
            "amfi": "100001",
            "folio": "555/01",
            "units": "10",
            "price": "100",
            "value": "1000.00",
            "cost": "900.00",
            "pnl": "100.00",
            "date": "31-Jan-2026",
        }

    def test_values_the_statement_does_not_print_stay_empty(self):
        _, _, etf, _, bond, nps = _rows(cas2csv_holdings(_demat_data()))
        # A fund held in the demat account has no folio; the client ID isn't one.
        assert (etf["folio"], etf["cost"], etf["pnl"]) == ("", "", "")
        # A face value isn't a price.
        assert (bond["price"], bond["value"]) == ("", "1000.00")
        assert (nps["account_type"], nps["account_name"], nps["client_id"]) == (
            "NPS",
            "PROT",
            "XXXX1234",
        )
        assert (nps["isin"], nps["dp_id"], nps["price"]) == ("", "", "25")

    def test_no_accounts_gives_only_the_header(self):
        data = _demat_data().model_copy(update={"accounts": [], "nps": None})
        assert _rows(cas2csv_holdings(data)) == []
