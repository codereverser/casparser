"""Top-level dispatcher for `casparser.read_cas_pdf`.

v1.0 reorganisation: pdfminer.six and PyMuPDF are gone. Everything
runs on pypdfium2 with parsers that consume structured page-object
data directly (no text-rendering / regex round-trip for NSDL+CDSL,
column-aware layout reading for CAMS+KFin).

The four issuer-specific parsers live alongside this file:

  cams_detailed.py  → CAMS / KFin DETAILED statements
  cams_summary.py   → CAMS / KFin SUMMARY statements
  nsdl.py           → NSDL Consolidated Account Statement
  cdsl.py           → CDSL Consolidated Account Statement

`read_cas_pdf` sniffs the issuer + statement variant from the PDF's
first page, dispatches to the right parser, optionally sorts
transactions chronologically, and returns either `CASData` (CAMS/KFin)
or `NSDLCASData` (NSDL/CDSL).
"""

from __future__ import annotations

import io
import warnings
from typing import Union

from casparser.enums import CASFileType, FileType
from casparser.exceptions import CASParseError
from casparser.types import CASData, NSDLCASData

from .detect import _open_document, detect_cas_type, detect_file_type
from .utils import cas2csv, cas2csv_summary, cas2json


def _sort_transactions(data: CASData) -> CASData:
    """For each scheme, sort transactions by date and re-compute the
    running balance from the opening balance."""
    for folio in data.folios:
        for idx, scheme in enumerate(folio.schemes):
            dates = [x.date for x in scheme.transactions]
            if dates == sorted(dates):
                continue
            sorted_txns = []
            balance = scheme.open
            for txn in sorted(scheme.transactions, key=lambda x: x.date):
                balance += txn.units or 0
                txn.balance = balance
                sorted_txns.append(txn)
            scheme.transactions = sorted_txns
            folio.schemes[idx] = scheme
    return data


def _enrich_demat_mutual_funds(data: NSDLCASData) -> NSDLCASData:
    """Backfill ``amfi`` / ``type`` on demat MF holdings from the ISIN DB.

    NSDL/CDSL statements list MF holdings by ISIN only, so — unlike the
    RTA (CAMS/KFin) `Scheme` rows — they arrive without an AMFI code or
    scheme type. Resolve both from the ISIN database in one batch so a
    demat holding can be reconciled with the same scheme parsed from an
    RTA CAS. Values already set by the parser are left untouched; ISINs
    the DB can't resolve stay ``None``.
    """
    from ._isin import batch_isin_metadata

    meta = batch_isin_metadata(mf.isin for account in data.accounts for mf in account.mutual_funds)
    for account in data.accounts:
        for mf in account.mutual_funds:
            amfi, scheme_type = meta.get(mf.isin, (None, None))
            if mf.amfi is None:
                mf.amfi = amfi
            if mf.type is None:
                mf.type = scheme_type
    return data


def _enrich_demat_equities(data: NSDLCASData) -> NSDLCASData:
    """Backfill ``symbol`` / ``exchange`` on demat equity holdings from the ISIN DB.

    NSDL/CDSL statements list equities by ISIN only, with no exchange ticker.
    Resolve the NSE trading symbol from the ISIN database in one batch so a
    consumer can price the holding via a symbol-keyed feed (e.g. Yahoo
    ``SYMBOL.NS``). Values already set by the parser are left untouched; ISINs
    the DB can't map to a symbol stay ``None``.
    """
    from ._isin import batch_equity_symbols

    symbols = batch_equity_symbols(eq.isin for account in data.accounts for eq in account.equities)
    for account in data.accounts:
        for eq in account.equities:
            symbol, exchange = symbols.get(eq.isin, (None, None))
            if eq.symbol is None:
                eq.symbol = symbol
            if eq.exchange is None:
                eq.exchange = exchange
    return data


def read_cas_pdf(
    filename: Union[str, io.IOBase],
    password: str,
    output: str = "dict",
    sort_transactions: bool = True,
    force_pdfminer: bool = False,
):
    """Parse a Consolidated Account Statement PDF.

    :param filename: path to the CAS PDF (or an open file-like object).
    :param password: PDF password (most CAS PDFs are encrypted with the
                     investor's PAN).
    :param output: `"dict"` (default) returns the typed model directly,
                   `"json"` returns its JSON serialisation, `"csv"`
                   returns a CSV string of transactions (DETAILED) or
                   holdings (SUMMARY). CSV is for CAMS / KFin only; a
                   NSDL / CDSL statement raises `ValueError`.
    :param sort_transactions: For CAMS / KFin DETAILED statements, sort
                              each scheme's transactions by date and
                              re-compute the running balance. Default
                              `True`.
    :param force_pdfminer: **Deprecated.** v1.0 dropped pdfminer in
                          favour of pypdfium2. Setting this to True
                          emits a `DeprecationWarning` and is otherwise
                          ignored.
    :return: `CASData` for CAMS/KFin issuers, `NSDLCASData` for
             NSDL/CDSL issuers, or a serialised form of either when
             `output` is `"json"` / `"csv"`.
    """
    if force_pdfminer:
        warnings.warn(
            "force_pdfminer is deprecated in casparser 1.0 — pdfminer "
            "is no longer a supported backend.",
            DeprecationWarning,
            stacklevel=2,
        )

    # Open the PDF exactly once and thread it through the detect /
    # parser / investor extractor calls — every pypdfium2 open re-runs
    # the password decrypt + content-stream parse, so the savings on
    # multi-page detailed statements are significant.
    # Open the document once and ALWAYS close it before returning.
    # pypdfium2 tracks pages / text-pages as children of the document;
    # leaving the document open leaks those handles and makes pdfium emit
    # "objects still open" at interpreter / library teardown. `close()`
    # cascades to all child handles created during parsing. The parsed
    # `data` is plain pydantic models holding no pdfium references, so it
    # is safe to return after the document is closed.
    doc = _open_document(filename, password)
    try:
        file_type = detect_file_type(filename, password, _doc=doc)
        if file_type == FileType.UNKNOWN:
            raise CASParseError(
                "Could not identify the CAS issuer. Supported issuers are "
                "CAMS, KFintech, NSDL, and CDSL."
            )
        if output == "csv" and file_type in (FileType.NSDL, FileType.CDSL):
            raise ValueError(
                "CSV output is not supported for NSDL / CDSL statements. "
                'Use output="json" or output="dict" instead.'
            )

        if file_type in (FileType.CAMS, FileType.KFINTECH):
            cas_type = detect_cas_type(filename, password, _doc=doc)
            if cas_type == CASFileType.DETAILED:
                from . import cams_detailed

                data: Union[CASData, NSDLCASData] = cams_detailed.parse(
                    filename,
                    password,
                    file_type=file_type,
                    _doc=doc,
                )
            elif cas_type == CASFileType.SUMMARY:
                from . import cams_summary

                data = cams_summary.parse(
                    filename,
                    password,
                    file_type=file_type,
                    _doc=doc,
                )
            else:
                raise CASParseError(
                    "Could not identify whether this is a DETAILED or "
                    "SUMMARY CAMS / KFin statement."
                )
            if sort_transactions and isinstance(data, CASData):
                data = _sort_transactions(data)
        elif file_type == FileType.NSDL:
            from . import nsdl

            data = nsdl.parse_nsdl(
                filename,
                password,
                file_type=FileType.NSDL,
                _doc=doc,
            )
        elif file_type == FileType.CDSL:
            from . import cdsl

            data = cdsl.parse_cdsl(
                filename,
                password,
                file_type=FileType.CDSL,
                _doc=doc,
            )
        else:  # pragma: no cover — handled above
            raise CASParseError(f"Unsupported file type: {file_type}")
    finally:
        doc.close()

    # Demat (NSDL/CDSL) MF holdings carry only an ISIN; enrich them with
    # AMFI code + scheme type so they match RTA-sourced schemes. Done
    # after the document is closed — the lookup needs no PDF handle.
    if isinstance(data, NSDLCASData):
        data = _enrich_demat_mutual_funds(data)
        data = _enrich_demat_equities(data)

    if output == "dict":
        return data
    if output == "csv":
        # SUMMARY statements carry no transactions; export their holdings
        # the way the CLI does instead of a header-only transactions CSV.
        if isinstance(data, CASData) and data.cas_type == CASFileType.SUMMARY.value:
            return cas2csv_summary(data)
        return cas2csv(data)
    return cas2json(data)


__all__ = ["read_cas_pdf"]
