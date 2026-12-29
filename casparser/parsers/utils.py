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


def cas2csv_summary(data: Union[CASData, NSDLCASData]) -> str:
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
        if isinstance(data, CASData) and data.folios is not None:
            current_amc = None
            for folio in data.folios:
                if current_amc != folio.amc:
                    current_amc = folio.amc
                for scheme in folio.schemes:
                    row = {
                        "amc": (current_amc or "").replace("\n", " "),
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
        elif isinstance(data, NSDLCASData):
            date_to = data.statement_period.to if data.statement_period else ""
            for account in data.accounts or []:
                for mf in account.mutual_funds:
                    row = {
                        "amc": getattr(mf, "amc", None) or account.name,
                        "folio": mf.folio or account.client_id or "",
                        "advisor": "N/A",
                        "registrar": "N/A",
                        "pan": "",
                        "scheme": (mf.name or "").replace("\n", " "),
                        "isin": mf.isin,
                        "amfi": mf.amfi or "",
                        "open": "0.00",
                        "close": mf.balance,
                        "value": mf.value,
                        "date": date_to,
                        "transactions": 0,
                    }
                    writer.writerow(row)
                for eq in account.equities:
                    row = {
                        "amc": account.name,
                        "folio": account.client_id or "",
                        "advisor": "N/A",
                        "registrar": "N/A",
                        "pan": "",
                        "scheme": (eq.name or "").replace("\n", " "),
                        "isin": eq.isin,
                        "amfi": "",
                        "open": "0.00",
                        "close": eq.num_shares,
                        "value": eq.value,
                        "date": date_to,
                        "transactions": 0,
                    }
                    writer.writerow(row)
        csv_fp.seek(0)
        csv_data = csv_fp.read()
        return csv_data


def cas2csv(data: Union[CASData, NSDLCASData]) -> str:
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
        if isinstance(data, CASData) and data.folios is not None:
            current_amc = None
            for folio in data.folios:
                if current_amc != folio.amc:
                    current_amc = folio.amc
                for scheme in folio.schemes:
                    for transaction in scheme.transactions:
                        row = {
                            "amc": (current_amc or "").replace("\n", " "),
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
        elif isinstance(data, NSDLCASData):
            date_to = data.statement_period.to if data.statement_period else ""
            for account in data.accounts or []:
                for mf in account.mutual_funds:
                    row = {
                        "amc": getattr(mf, "amc", None) or account.name,
                        "folio": mf.folio or account.client_id or "",
                        "pan": "",
                        "scheme": (mf.name or "").replace("\n", " "),
                        "advisor": "N/A",
                        "isin": mf.isin,
                        "amfi": mf.amfi or "",
                        "date": date_to,
                        "description": "Closing Balance",
                        "amount": mf.value,
                        "units": mf.balance,
                        "nav": mf.nav,
                        "balance": mf.balance,
                        "type": "BALANCE",
                        "dividend": "",
                    }
                    writer.writerow(row)
                for eq in account.equities:
                    row = {
                        "amc": account.name,
                        "folio": account.client_id or "",
                        "pan": "",
                        "scheme": (eq.name or "").replace("\n", " "),
                        "advisor": "N/A",
                        "isin": eq.isin,
                        "amfi": "",
                        "date": date_to,
                        "description": "Closing Balance",
                        "amount": eq.value,
                        "units": eq.num_shares,
                        "nav": eq.price,
                        "balance": eq.num_shares,
                        "type": "BALANCE",
                        "dividend": "",
                    }
                    writer.writerow(row)
        csv_fp.seek(0)
        csv_data = csv_fp.read()
        return csv_data
