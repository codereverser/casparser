import csv
import io
from typing import Union

from casparser.types import CASData, NSDLCASData


def is_close(a0, a1, tol=1.0e-4):
    """
    Check if two elements are almost equal with a tolerance.

    :param a0: number to compare
    :param a1: number to compare
    :param tol: The absolute tolerance
    :return: Returns true if the values are almost equal
    """
    return abs(a0 - a1) < tol


def cas2json(data: Union[CASData, NSDLCASData]) -> str:
    return data.model_dump_json(by_alias=True)


def cas2csv_summary(data: CASData) -> str:
    with io.StringIO() as csv_fp:
        header = [
            "amc",
            "folio",
            "advisor",
            "registrar",
            "pan",
            "scheme",
            "isin",
            "amfi",
            "open",
            "close",
            "value",
            "date",
            "transactions",
        ]
        writer = csv.DictWriter(csv_fp, fieldnames=header)
        writer.writeheader()
        current_amc = None
        for folio in data.folios:
            if current_amc != folio.amc:
                current_amc = folio.amc
            for scheme in folio.schemes:
                row = {
                    "amc": current_amc.replace("\n", " "),
                    "folio": folio.folio,
                    "advisor": scheme.advisor,
                    "registrar": scheme.rta,
                    "pan": folio.PAN,
                    "scheme": scheme.scheme.replace("\n", " "),
                    "isin": scheme.isin,
                    "amfi": scheme.amfi,
                    "open": scheme.open,
                    "close": scheme.close,
                    "value": scheme.valuation.value,
                    "date": scheme.valuation.date,
                    "transactions": len(scheme.transactions),
                }
                writer.writerow(row)
        csv_fp.seek(0)
        csv_data = csv_fp.read()
        return csv_data


def cas2csv(data: CASData) -> str:
    with io.StringIO() as csv_fp:
        header = [
            "amc",
            "folio",
            "pan",
            "scheme",
            "advisor",
            "isin",
            "amfi",
            "date",
            "description",
            "amount",
            "units",
            "nav",
            "balance",
            "type",
            "dividend",
        ]
        writer = csv.DictWriter(csv_fp, fieldnames=header)
        writer.writeheader()
        current_amc = None
        for folio in data.folios:
            if current_amc != folio.amc:
                current_amc = folio.amc
            for scheme in folio.schemes:
                for transaction in scheme.transactions:
                    row = {
                        "amc": current_amc.replace("\n", " "),
                        "folio": folio.folio,
                        "pan": folio.PAN,
                        "scheme": scheme.scheme.replace("\n", " "),
                        "advisor": scheme.advisor,
                        "isin": scheme.isin,
                        "amfi": scheme.amfi,
                        "date": transaction.date,
                        "description": transaction.description.replace("\n", " "),
                        "amount": transaction.amount,
                        "units": transaction.units,
                        "nav": transaction.nav,
                        "balance": transaction.balance,
                        "type": transaction.type,
                        "dividend": transaction.dividend_rate,
                    }
                    writer.writerow(row)
        csv_fp.seek(0)
        csv_data = csv_fp.read()
        return csv_data


def cas2csv_holdings(data: NSDLCASData) -> str:
    """Holdings of an NSDL / CDSL statement, one row per holding.

    A column is empty when the statement doesn't print the value (or it
    doesn't apply), rather than filled with something derived."""
    header = [
        "account_type",
        "account_name",
        "dp_id",
        "client_id",
        "kind",
        "name",
        "isin",
        "amfi",
        "folio",
        "units",
        "price",
        "value",
        "cost",
        "pnl",
        "date",
    ]
    with io.StringIO() as csv_fp:
        writer = csv.DictWriter(csv_fp, fieldnames=header, restval="")
        writer.writeheader()

        def write(common: dict, kind: str, name: str, **values):
            writer.writerow(
                {
                    **common,
                    "kind": kind,
                    "name": (name or "").replace("\n", " "),
                    "date": data.statement_period.to,
                    **values,
                }
            )

        for account in data.accounts:
            common = {
                "account_type": account.type,
                "account_name": account.name.replace("\n", " "),
                "dp_id": account.dp_id,
                "client_id": account.client_id,
            }
            for equity in account.equities:
                write(
                    common,
                    "equity",
                    equity.name,
                    isin=equity.isin,
                    units=equity.num_shares,
                    price=equity.price,
                    value=equity.value,
                )
            for fund in account.mutual_funds:
                write(
                    common,
                    "mutual_fund",
                    fund.name,
                    isin=fund.isin,
                    amfi=fund.amfi,
                    folio=fund.folio,
                    units=fund.balance,
                    price=fund.nav,
                    value=fund.value,
                    cost=fund.total_cost,
                    pnl=fund.pnl,
                )
            for bond in account.bonds:
                # Some layouts print only a face value, which isn't a price.
                write(
                    common,
                    "bond",
                    bond.name,
                    isin=bond.isin,
                    units=bond.num_bonds,
                    price=bond.market_price,
                    value=bond.value,
                )
        if data.nps is not None:
            common = {
                "account_type": "NPS",
                "account_name": data.nps.nps_sp,
                "client_id": data.nps.pran,
            }
            for scheme in data.nps.schemes:
                write(
                    common,
                    "nps",
                    scheme.scheme,
                    units=scheme.units,
                    price=scheme.nav,
                    value=scheme.value,
                )
        return csv_fp.getvalue()
