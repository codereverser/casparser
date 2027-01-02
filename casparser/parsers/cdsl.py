"""Dedicated CDSL parser.

Like `nsdl_parser`, this consumes structured `Block`/`Cell` data from
`pageobj.extract_blocks` and emits an `NSDLCASData` directly — no
detour through PROD's `process_cdsl_text`.

CDSL CAS layout (in document order; absolute page numbers vary by
holding count):

  - **Cover + account roster** — investor address block followed by the
    "Account Type / Account Details / ISINs / Value" summary table that
    enumerates each demat account and the MF-folios pseudo-account.
  - **Per-MF-folio descriptive blocks** — AMC Name, Scheme Name,
    Folio No, KYC, ISIN/UCC/RTA, one block group per folio. No
    balances here.
  - **Per-account transaction sections + holdings tables** — each
    section starts with `DP Name : <broker> ... BO ID :
    <dpid+clientid>`, followed by transactions, then a
    `HOLDING STATEMENT AS ON` header and the holdings table itself
    (9-10 cells per row).
  - **`MUTUAL FUND UNITS HELD AS ON` table** — one row per MF folio
    with full P&L (scheme name, ISIN, folio, ARN code, units, NAV,
    invested, current value, TER, commission, profit, return%).
  - **Notes / footer** at the end.

Some CDSL PDFs ship with a heavy Hindi-font overlay that makes
roughly half the table cells unreadable by content-stream extraction
(PROD fails on them too). The atom-level overlay filter in
`extract.py` recovers most of these; the remainder need a smarter
font-aware extractor and are out of scope here.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Tuple

from casparser.enums import FileType
from casparser.types import (
    DematAccount,
    DematOwner,
    Equity,
    MutualFund,
    NPSAccount,
    NPSScheme,
    NSDLCASData,
    StatementPeriod,
)

from . import pageobj
from ._investor import extract_nsdl_cdsl_investor
from ._isin import resolve_isin_by_amc_code
from .pageobj import Block, one_line

# --- patterns ---

ISIN_RE = re.compile(r"^[A-Z]{2}[0-9A-Z]{9}\d$")
INF_ISIN_RE = re.compile(r"^INF[0-9A-Z]{8}\d$")
INE_ISIN_RE = re.compile(r"^IN[E9][0-9A-Z]{8}\d$")
# CDSL sometimes drops the leading zero on fractional values (e.g. a
# `0.196` unit balance prints as `.196`), so the integer part is
# optional when a decimal part is present.
NUMERIC_RE = re.compile(r"^-?(?:[\d,]+(?:\.\d+)?|\.\d+)$")
# A long CDSL folio wraps its tail onto the next display line, which the
# extractor emits as a separate cell — e.g. folio "91012112582/0" splits
# into "910121125" | "82/0". The tail is a `<digits>/<digits>` token; we
# splice it back onto the folio head (the on-page hyphen at the wrap is
# only a line-break indicator, absent from the authoritative
# "Folio No :" block).
FOLIO_TAIL_RE = re.compile(r"\d+/\d+")
# Folio token when the ISIN cell is omitted: digits (at least 4) or `<digits>/<digits>`.
MF_FOLIO_RE = re.compile(r"^\d{4,}(?:/\d+)?$")
# Prefix of a malformed/partial ISIN cell so we don't treat a following folio as missing-ISIN.
_PARTIAL_ISIN_RE = re.compile(r"^IN[EF9][0-9A-Z\u00ad\n-]{3,}")

# Scheme code -> descriptive entries (scheme_name, scheme_code, folio, isin, ucc).
SchemeMeta = Dict[str, List[Dict[str, str]]]

PERIOD_RE = re.compile(
    r"(?:for\s+the\s+period\s+from|statement\s+for\s+the\s+period\s+from)\s+"
    r"(\d{2}[-/][A-Za-z0-9]{2,3}[-/]\d{4})\s+to\s+(\d{2}[-/][A-Za-z0-9]{2,3}[-/]\d{4})",
    re.I,
)

DEMAT_TYPE_RE = re.compile(r"^(CDSL|NSDL)\s+Demat\s+Account\s*$", re.I)
PAN_RE = re.compile(r"(.+?)\s*\(\s*PAN\s*:\s*([^)]+?)\s*\)", re.I)
# Cover-page holder field on older templates (#180 follow-up): the label
# may share a cell with the name(s), sit in its own cell/block, or head
# the summary table's name column (value printed below it, same column).
COVER_NAME_RE = re.compile(r"Name\s*/\s*Joint\s+Names?\s*\(\s*s\s*\)\s*:?\s*(.*)", re.I | re.S)

# Page-2 summary row carries `DP Id: <dp> Client Id : <client>`
# (whitespace around the colons varies).
SUMMARY_DPC_RE = re.compile(
    r"DP\s*Id\s*:\s*(\S+?)\s+Client\s*Id\s*:\s*(\d+)",
    re.I,
)
# Per-account holdings header: `DP Name : <broker>  DP ID : <dp>
# CLIENT ID : <client>`.
SECTION_DPC_RE = re.compile(
    r"DP\s*Name\s*:\s*(.+?)\s+DP\s*ID\s*:\s*(\S+)\s+CLIENT\s*ID\s*:\s*(\S+)",
    re.I | re.S,
)
# Transaction-page header: `DP Name : <broker>  BO ID : <16-char id>`.
# The id concatenates DP ID + Client ID, both 8 chars. CDSL DP IDs are
# numeric, NSDL DP IDs start with `IN`, so the 16-char field can be all
# digits (CDSL) or two letters + 14 digits (NSDL). Statements with Hindi
# and regional-language label layers repeat the label before the id
# (`BO ID : BO ID: BO ஐடி : <id>`, #162): `BO ID` or `DPID` again, or
# non-ASCII words after an optional `BO` / `DPID`, each up to a colon.
SECTION_BOID_RE = re.compile(
    r"DP\s*Name\s*:\s*(.+?)\s+(?:BO\s*ID|DPID)\s*:\s*"
    r"(?:(?:BO\s*ID|DPID|(?:(?:BO|DPID)\s*)?"
    r"(?-i:[^\x00-\x7F\s]+(?:\s+[^\x00-\x7F\s]+)*))\s*:\s*)*"
    r"([A-Z0-9]{16})",
    re.I | re.S,
)

# --- NPS section patterns ---
# An NPS holding row's scheme name always begins with this marker.
NPS_SCHEME_MARKER = "nps trust"
# `NPS-SP : PROT   PRAN ID : <masked>` — service provider (CRA) + PRAN.
NPS_SP_RE = re.compile(r"NPS[-\s]*SP\s*:\s*([A-Za-z0-9]+)", re.I)
NPS_PRAN_RE = re.compile(r"PRAN\s*ID\s*:\s*([A-Z0-9]+)", re.I)
# `Portfolio Value ` 56,05,171.60 as on 31-03-2026` — reported NPS total.
NPS_VALUE_RE = re.compile(r"Portfolio\s+Value[^\d]*([\d,]+\.\d+)", re.I)
# Tier ("TIER I"/"TIER II") and asset class ("SCHEME E/C/G/A") in the name.
NPS_TIER_RE = re.compile(r"\bTIER\s*[-\s]*(I{1,2}|1|2)\b", re.I)
NPS_ASSET_RE = re.compile(r"\bSCHEME\s+([A-Za-z])\b")
# Text that marks a block as genuine NPS holding content (scheme name /
# fund manager lines). Used to skip page furniture (bank header, tab bar,
# investor name, column headers, "Page N of M" footer) that gets interleaved
# when a scheme row straddles a page break.
NPS_HOLDING_TEXT_RE = re.compile(
    r"NPS\s+TRUST|PENSION\s+FUND|MANAGEMENT\s+LIMITED|SCHEME\s+[A-Z0-9]\s*-\s*TIER",
    re.I,
)
# Minimum x-gap (points) that separates the two text columns (scheme name |
# fund manager). Wrapped lines within a column share an x, so any gap this
# large is a real column boundary — layout-independent, unlike a fixed x.
_NPS_COL_GAP_MIN = 150.0


# --- decimal helpers ---


def _to_decimal(text) -> Decimal:
    if text is None:
        return Decimal(0)
    s = str(text).replace(",", "").strip()
    if not s or s in ("-", "--", "N.A", "NA"):
        return Decimal(0)
    try:
        return Decimal(s)
    except InvalidOperation:
        return Decimal(0)


def _opt_decimal(text) -> Optional[Decimal]:
    if text is None:
        return None
    s = str(text).replace(",", "").strip()
    if not s or s in ("-", "--", "N.A", "NA"):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _looks_numeric(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    return bool(NUMERIC_RE.match(s))


def _rel_close(a: Decimal, b: Decimal, rel: Decimal = Decimal("0.005")) -> bool:
    if b == 0:
        return abs(a) <= Decimal("0.01")
    return abs(a - b) / abs(b) <= rel


def _resolve_cdsl_mf_pnl_returns(
    numerics: List[str],
    value: Decimal,
    invested: Optional[Decimal],
    has_distrib_col: bool,
) -> Tuple[Optional[Decimal], Optional[Decimal]]:
    """Assign profit and return% from the post-value numeric tail.

    Positional ``numerics[-2]`` / ``[-1]`` is wrong when the statement
    omits a printed profit column and only shows return% — identity
    ``value - invested`` picks profit when present; otherwise leave
    ``pnl`` unset and treat a small trailing % as ``return_``."""
    if not has_distrib_col:
        return None, None

    value_idx = 3 if len(numerics) >= 4 else 2
    remaining = [_to_decimal(n) for n in numerics[value_idx + 1 :]]
    remaining = [r for r in remaining if r != 0]

    expected_pnl: Optional[Decimal] = None
    if invested is not None and invested > 0:
        expected_pnl = value - invested

    pnl: Optional[Decimal] = None
    ret: Optional[Decimal] = None

    if expected_pnl is not None:
        for r in remaining:
            if _rel_close(r, expected_pnl):
                pnl = r
                break
        if pnl is None and len(numerics) >= 6:
            pos_pnl = _opt_decimal(numerics[-2])
            if pos_pnl is not None and _rel_close(pos_pnl, expected_pnl):
                pnl = pos_pnl

    others = [r for r in remaining if r != pnl]
    if pnl is not None and others:
        ret = others[-1]
    elif pnl is None and expected_pnl is not None:
        for r in others:
            if abs(r) < Decimal("100"):
                ret = r
                break
    elif len(numerics) >= 5:
        ret = _opt_decimal(numerics[-1])

    if pnl == 0:
        pnl = None
    if ret == 0:
        ret = None
    return pnl, ret


# --- account key utilities ---


def _full_type(type_word: str) -> str:
    return f"{type_word.upper()} Demat Account"


def _account_key(type_word: str, dp_id: str, client_id: str) -> Tuple[str, str, str]:
    return (type_word.upper(), dp_id.strip(), client_id.strip())


def _split_bo_id(bo_id: str) -> Tuple[str, str, str]:
    """16-char BO ID → `(type_word, dp_id, client_id)`.

    NSDL DP IDs start with `IN` (8 chars total), CDSL DP IDs are pure
    digits. Both followed by an 8-digit Client ID."""
    if len(bo_id) != 16:
        return "", "", ""
    if bo_id[:2].upper() == "IN":
        return "NSDL", bo_id[:8], bo_id[8:]
    if bo_id.isdigit():
        return "CDSL", bo_id[:8], bo_id[8:]
    return "", "", ""


# --- parser entry point ---


def _norm_tier(t: str) -> str:
    return {"1": "I", "2": "II"}.get(t.upper(), t.upper())


def _is_nps_holding_block(block: Block) -> bool:
    """True when a block is part of an NPS holding row — it carries a numeric
    (units/nav) cell or scheme/fund-manager text. Everything else in the
    holding region (bank header, tab bar, investor name, column headers,
    "Page N of M" footer) is page furniture and is skipped."""
    for c in block.cells:
        if _looks_numeric(c.text):
            return True
        if NPS_HOLDING_TEXT_RE.search(c.text):
            return True
    return False


def _build_nps_scheme(cells: list) -> Optional[NPSScheme]:
    """Build one NPSScheme from an accumulated holding-row cell buffer.

    A scheme row spans several extractor lines: two text columns (scheme
    name, fund manager) and two numeric cells (units, then nav). Text is
    grouped into the two columns by a coarse x split; the numeric cells are
    assigned by order (left = units, right = nav). value = units * nav.
    Rows without both numerics (e.g. redacted) are skipped.
    """
    text_cells = [c for c in cells if c.text.strip() and not _looks_numeric(c.text)]
    num_cells = sorted((c for c in cells if _looks_numeric(c.text)), key=lambda c: c.x_left)
    # Split the two text columns (scheme name | fund manager) by the largest
    # x-gap rather than a fixed threshold — column x-positions drift between
    # CAS versions. Left cluster = scheme name, right = fund manager.
    by_x = sorted(text_cells, key=lambda c: c.x_left)
    split = len(by_x)
    if len(by_x) >= 2:
        max_gap, at = max(
            (by_x[i + 1].x_left - by_x[i].x_left, i + 1) for i in range(len(by_x) - 1)
        )
        if max_gap >= _NPS_COL_GAP_MIN:
            split = at
    name_cells = sorted(by_x[:split], key=lambda c: -c.y_top)
    fm_cells = sorted(by_x[split:], key=lambda c: -c.y_top)
    scheme = one_line(*(c.text for c in name_cells))
    scheme = re.sub(r"\s+", " ", scheme)
    if NPS_SCHEME_MARKER not in scheme.lower():
        return None
    if len(num_cells) < 2:
        return None  # units / nav not present (redacted) — cannot form a holding
    fund_manager = one_line(*(c.text for c in fm_cells))
    fund_manager = re.sub(r"\s+", " ", fund_manager) or None
    units = _to_decimal(num_cells[0].text)
    nav = _to_decimal(num_cells[1].text)
    tier = None
    if m := NPS_TIER_RE.search(scheme):
        tier = _norm_tier(m.group(1))
    asset_class = None
    if m := NPS_ASSET_RE.search(scheme):
        asset_class = m.group(1).upper()
    return NPSScheme(
        scheme=scheme,
        fund_manager=fund_manager,
        tier=tier,
        asset_class=asset_class,
        units=units,
        nav=nav,
        value=(units * nav).quantize(Decimal("0.01")),
    )


def _parse_nps(blocks: List[Block]) -> Optional[NPSAccount]:
    """Extract the NPS holdings section (if present) from a CDSL CAS.

    Holdings only — the NPS transaction statement is intentionally not
    parsed. Scans for the NPS `HOLDING STATEMENT` region (identified by its
    `NPS TRUST-` scheme rows) and reads scheme name / fund manager /
    units / nav; PRAN + NPS-SP + reported portfolio value from the section
    text. Returns None when the CAS has no NPS section.
    """
    nps_sp: Optional[str] = None
    pran: Optional[str] = None
    value: Optional[Decimal] = None
    schemes: List[NPSScheme] = []
    mode: Optional[str] = None  # None | "txn" | "holding"
    buf: list = []

    def flush() -> None:
        nonlocal buf
        if buf:
            sc = _build_nps_scheme(buf)
            if sc is not None:
                schemes.append(sc)
            buf = []

    for b in blocks:
        txt = b.text()
        low = txt.lower()
        if nps_sp is None and (m := NPS_SP_RE.search(txt)):
            nps_sp = m.group(1)
        if pran is None and (m := NPS_PRAN_RE.search(txt)):
            pran = m.group(1)
        if "statement of transactions" in low:
            flush()
            mode = "txn"
            continue
        if "holding statement" in low and "as on" in low:
            flush()
            mode = "holding"
            continue
        if "portfolio value" in low:
            # Closes the NPS holding region; capture the reported total only
            # when we are actually closing NPS holdings (schemes seen).
            if (schemes or buf) and (m := NPS_VALUE_RE.search(txt)):
                value = _to_decimal(m.group(1))
            flush()
            mode = None
            continue
        if "nps investment summary" in low:
            flush()
            mode = None
            continue
        if mode != "holding":
            continue
        starts_scheme = any(c.text.strip().lower().startswith(NPS_SCHEME_MARKER) for c in b.cells)
        if starts_scheme:
            flush()
            buf = list(b.cells)
        elif buf and _is_nps_holding_block(b):
            # Only holding content extends the row buffer; page furniture
            # (bank header, tab bar, investor name, column headers, footer)
            # interleaved across a page break is skipped so it doesn't leak
            # into the scheme name of a row that straddles two pages.
            buf.extend(b.cells)
    flush()

    if not schemes and value is None and nps_sp is None and pran is None:
        return None
    if value is None:
        value = sum((s.value for s in schemes), Decimal(0))
    return NPSAccount(pran=pran, nps_sp=nps_sp, value=value, schemes=schemes)


def parse_cdsl(
    pdf_path: str,
    password: str,
    file_type: FileType = FileType.CDSL,
    *,
    _doc=None,
) -> NSDLCASData:
    atoms = pageobj.extract_atoms(pdf_path, password, _doc=_doc)
    blocks = pageobj.blocks_from_atoms(atoms)
    period = _find_period(blocks) or StatementPeriod(**{"from": "", "to": ""})

    # Phase 1: account roster from page 2 summary.
    accounts_by_key: Dict[Tuple[str, str, str], DematAccount] = {}
    ordered_accounts: List[DematAccount] = []
    mf_folios_account: Optional[DematAccount] = None
    pending_owners: List[DematOwner] = []

    for b in blocks:
        if b.page != 2:
            continue
        txt = b.text()
        ltxt = txt.lower()
        if "in the single name of" in ltxt or "in the joint name" in ltxt:
            pending_owners = []
            continue
        if PAN_RE.search(txt) and "Mutual" not in txt:
            for m in PAN_RE.finditer(txt):
                pending_owners.append(
                    DematOwner(
                        name=m.group(1).strip(),
                        PAN=m.group(2).strip(),
                    )
                )
            continue
        if _is_summary_demat_row(b):
            ac, key = _account_from_summary_row(b, pending_owners)
            if key not in accounts_by_key:
                accounts_by_key[key] = ac
                ordered_accounts.append(ac)
            continue
        if _is_summary_mf_folios_row(b):
            if mf_folios_account is None:
                mf_folios_account = _mf_folios_account_from_summary(b, pending_owners)
                ordered_accounts.append(mf_folios_account)
            continue

    # Older templates (seen from 2017) have no page-2 summary: the account
    # sections start on page 2, and accounts are created as they appear (#180).
    no_roster = not ordered_accounts
    first_page = 2 if no_roster else 3

    # No roster means no PAN owners were harvested either. Older templates
    # print the holder name(s) on page 1 instead, with no PAN anywhere, so
    # fall back to those (name-only) for on-demand accounts.
    if no_roster and not pending_owners:
        pending_owners = _cover_owners(blocks)

    # Phase 2: scheme-code → (ISIN, UCC, folio, name) map from the
    # descriptive MF blocks that follow the roster page. Their page
    # span depends on how many MF folios the investor holds; we
    # bound-scan from there up to the start of the per-account
    # transaction section (detected via the `BO ID :` / `DPID :`
    # marker), and only consume blocks that match the descriptive
    # template (Scheme Name + Scheme Code + ISIN + UCC).
    # Scheme code -> every descriptive entry with that code. Codes are not
    # unique: the Growth and IDCW options of one fund, or two folios of it,
    # can share one (#169).
    scheme_meta: SchemeMeta = {}
    pending_scheme: Dict[str, str] = {}
    for b in blocks:
        if b.page < first_page:
            continue
        if SECTION_BOID_RE.search(b.text()):
            break
        txt = b.text()
        if "Scheme Name :" in txt and "Scheme Code :" in txt:
            sm = re.search(
                r"Scheme\s*Name\s*:\s*(.+?)\s+Scheme\s*Code\s*:\s*(\S+)",
                txt,
                re.S,
            )
            if sm:
                pending_scheme = {
                    "scheme_name": one_line(sm.group(1)),
                    "scheme_code": sm.group(2).strip(),
                }
        elif "Folio No :" in txt:
            fm = re.search(r"Folio\s*No\s*:\s*(\S+)", txt)
            if fm:
                pending_scheme["folio"] = fm.group(1)
        elif "ISIN :" in txt and "UCC" in txt:
            im = re.search(r"ISIN\s*:\s*(\S+)", txt)
            um = re.search(r"UCC\s*:\s*([\w/]+)?", txt)
            if im and pending_scheme.get("scheme_code"):
                pending_scheme["isin"] = im.group(1)
                if um and um.group(1):
                    pending_scheme["ucc"] = um.group(1)
                scheme_meta.setdefault(pending_scheme["scheme_code"], []).append(
                    dict(pending_scheme)
                )
                pending_scheme = {}

    inferred_isin_notes: List[str] = []

    def section_account(type_word, broker, dp_id, client_id) -> Optional[DematAccount]:
        """The account a section header names. One missing from the roster is
        skipped, unless the statement has no roster at all."""
        key = _account_key(type_word, dp_id, client_id)
        if no_roster and key not in accounts_by_key:
            accounts_by_key[key] = DematAccount(
                name=one_line(broker),
                type=f"{type_word} Demat Account",
                dp_id=dp_id,
                client_id=client_id,
                folios=0,
                balance=Decimal(0),
                owners=list(pending_owners),
                equities=[],
                mutual_funds=[],
            )
            ordered_accounts.append(accounts_by_key[key])
        return accounts_by_key.get(key)

    # Phase 3: walk all post-cover pages for holdings tables.
    # With a roster we skip pages 1-2 (cover + roster) because its lines
    # contain CDSL/NSDL identifiers that would otherwise look like
    # section headers; the dispatch logic below handles the rest.
    cur_account: Optional[DematAccount] = None
    cur_mode: Optional[str] = None  # 'equities' | 'mf_holdings'

    for b in blocks:
        if b.page < first_page:
            continue
        txt = b.text()
        ltxt = txt.lower()

        # Per-account section header — `DP Name : ... BO ID : ...`
        # or `DP Name : ... DPID : ...` (NSDL variant) form.
        m = SECTION_BOID_RE.search(txt)
        if m:
            broker = m.group(1).strip()
            bo_id = m.group(2)
            type_word, dp_id, client_id = _split_bo_id(bo_id)
            if type_word:
                cur_account = section_account(type_word, broker, dp_id, client_id)
                cur_mode = None
                continue

        # Or "DP Name : ... DP ID : ... CLIENT ID : ..."
        m = SECTION_DPC_RE.search(txt)
        if m:
            type_word = "CDSL"
            if "NSDL" in txt.upper() and "CDSL" not in txt.upper():
                type_word = "NSDL"
            broker, dp_id, client_id = m.groups()
            cur_account = section_account(type_word, broker, dp_id.strip(), client_id.strip())
            cur_mode = None
            continue

        # Transaction-statement section — switch OFF holdings mode so
        # transaction rows aren't parsed as equity rows.
        if "statement of transactions" in ltxt:
            cur_mode = None
            continue

        # Holdings section markers
        if "holding statement" in ltxt and "as on" in ltxt:
            cur_mode = "equities"
            continue
        if "mutual fund units held as on" in ltxt:
            if no_roster and mf_folios_account is None:
                mf_folios_account = DematAccount(
                    name="Mutual Fund Folios",
                    type="Mutual Fund Folios",
                    folios=0,
                    balance=Decimal(0),
                    owners=list(pending_owners),
                    equities=[],
                    mutual_funds=[],
                )
                ordered_accounts.append(mf_folios_account)
            cur_account = mf_folios_account
            cur_mode = "mf_holdings"
            continue

        # Skip column-header rows
        if _is_holdings_header(b) or _is_total_row(b):
            continue

        # Holdings rows
        if cur_account is None or cur_mode is None:
            continue
        if cur_mode == "equities":
            row = _parse_holdings_row(b)
            if row is None:
                pass
            else:
                isin, name, num_shares, price, value = row
                # CDSL Demat statements list ETFs (ISIN starting with
                # INF) in the same holdings table as equities, but
                # they're semantically mutual-fund units. Route them
                # to the mutual_funds list to mirror PROD's
                # classification.
                if INF_ISIN_RE.match(isin):
                    cur_account.mutual_funds.append(
                        MutualFund(
                            name=name,
                            isin=isin,
                            balance=num_shares,
                            nav=price,
                            value=value,
                        )
                    )
                else:
                    cur_account.equities.append(
                        Equity(
                            name=name,
                            isin=isin,
                            num_shares=num_shares,
                            price=price,
                            value=value,
                        )
                    )
        elif cur_mode == "mf_holdings":
            mf = _parse_mf_holdings_row(b, scheme_meta, inferred_isin_notes)
            if mf:
                cur_account.mutual_funds.append(mf)

    parse_warnings: List[str] = list(inferred_isin_notes)
    for ac in ordered_accounts:
        holdings_sum = (
            sum((e.value for e in ac.equities), Decimal(0))
            + sum((m.value for m in ac.mutual_funds), Decimal(0))
            + sum((b.value for b in ac.bonds), Decimal(0))
        )
        if no_roster:
            ac.folios = len(ac.equities) + len(ac.mutual_funds) + len(ac.bonds)
            ac.balance = holdings_sum
        if abs(holdings_sum - ac.balance) > Decimal("0.01"):
            parse_warnings.append(
                f"{ac.type} ({ac.name}): parsed holdings value {holdings_sum} "
                f"does not match statement balance {ac.balance}"
            )

    if no_roster and ordered_accounts:
        parse_warnings.append(
            "No account summary was found on page 2: account balances were added up "
            "from the parsed holdings, so a missing holding can't be detected"
        )

    return NSDLCASData(
        statement_period=period,
        accounts=ordered_accounts,
        investor_info=extract_nsdl_cdsl_investor(
            pdf_path,
            password,
            _atoms=atoms,
        ),
        file_type=file_type,
        nps=_parse_nps(blocks),
        parse_warnings=parse_warnings,
    )


# --- summary-row recognisers (page 2) ---


def _is_summary_demat_row(block: Block) -> bool:
    """Recognise both physical layouts of the page-2 demat summary row.

    PDFium can either join the broker and DP/client details into one
    cell or expose them as two adjacent cells.  Both layouts represent
    the same logical row::

        Type | "<BROKER>\nDP Id:... Client Id:..." | folios | value
        Type | <BROKER> | "DP Id:... Client Id:..." | folios | value
    """
    if len(block.cells) not in (4, 5):
        return False
    if not DEMAT_TYPE_RE.match(block.cells[0].text.strip()):
        return False
    return any(SUMMARY_DPC_RE.search(cell.text) for cell in block.cells[1:])


def _is_summary_mf_folios_row(block: Block) -> bool:
    if len(block.cells) != 4:
        return False
    return bool(re.match(r"^Mutual\s+Fund\s+Folios", block.cells[0].text.strip(), re.I))


def _account_from_summary_row(
    block: Block, owners: List[DematOwner]
) -> Tuple[DematAccount, Tuple[str, str, str]]:
    """Build an account from either supported page-2 summary layout."""
    type_word = DEMAT_TYPE_RE.match(block.cells[0].text.strip()).group(1).upper()
    dp_cell_idx = next(
        (
            index
            for index in range(1, len(block.cells))
            if SUMMARY_DPC_RE.search(block.cells[index].text)
        ),
        1,
    )
    dp_cell_text = block.cells[dp_cell_idx].text
    dpc = SUMMARY_DPC_RE.search(dp_cell_text)
    dp_id = dpc.group(1) if dpc else ""
    client_id = dpc.group(2) if dpc else ""
    broker_fragments = []
    for cell in block.cells[1 : dp_cell_idx + 1]:
        for line in cell.text.split("\n"):
            fragment = SUMMARY_DPC_RE.sub("", line).strip()
            if fragment:
                broker_fragments.append(fragment)
    broker = " ".join(broker_fragments)
    folios = int(_to_decimal(block.cells[-2].text))
    balance = _to_decimal(block.cells[-1].text)
    ac = DematAccount(
        name=broker,
        type=_full_type(type_word),
        dp_id=dp_id,
        client_id=client_id,
        folios=folios,
        balance=balance,
        owners=list(owners),
        equities=[],
        mutual_funds=[],
    )
    return ac, _account_key(type_word, dp_id, client_id)


def _mf_folios_account_from_summary(block: Block, owners: List[DematOwner]) -> DematAccount:
    folios_m = re.search(r"(\d+)", block.cells[1].text)
    folios = int(folios_m.group(1)) if folios_m else 0
    balance = _to_decimal(block.cells[3].text)
    return DematAccount(
        name="Mutual Fund Folios",
        type="Mutual Fund Folios",
        dp_id="",
        client_id="",
        folios=folios,
        balance=balance,
        owners=list(owners),
        equities=[],
        mutual_funds=[],
    )


def _cover_owners(blocks: List[Block]) -> List[DematOwner]:
    """Holder name(s) from the page-1 `Name/Joint Name(s)` field.

    Older templates print no PAN anywhere, so entries are name-only
    unless a `(PAN:...)` happens to be printed after a name. Joint
    holders are split on newlines and on ` & ` within a line. Returns
    [] when the field is absent or carries no name."""
    page1 = [b for b in blocks if b.page == 1]
    for idx, block in enumerate(page1):
        for cell_idx, cell in enumerate(block.cells):
            m = COVER_NAME_RE.search(cell.text)
            if not m:
                continue
            parts = [m.group(1).strip()]
            if not any(parts) and len(block.cells) == 2 and cell_idx == 0:
                # Label | value row.
                parts.append(block.cells[1].text.strip())
            if not any(parts):
                # Label alone, or the header of the summary table's name
                # column: the value is the first cell below it in the
                # same column (x-ranges overlap), skipping labelled
                # fields (text carrying a colon).
                for below in page1[idx + 1 :]:
                    hit = next(
                        (
                            c.text.strip()
                            for c in below.cells
                            if c.text.strip()
                            and ":" not in c.text
                            and max(c.x_left, cell.x_left) < min(c.x_right, cell.x_right)
                        ),
                        None,
                    )
                    if hit:
                        parts = [hit]
                        break
            owners: List[DematOwner] = []
            for line in "\n".join(p for p in parts if p).splitlines():
                for part in re.split(r"\s*&\s*", line.strip().strip(",")):
                    part = part.strip().rstrip(":").strip()
                    if not part:
                        continue
                    pan = None
                    if pm := PAN_RE.search(part):
                        part, pan = pm.group(1).strip(), pm.group(2).strip()
                    if part:
                        owners.append(DematOwner(name=one_line(part), PAN=pan))
            return owners
    return []


# --- helpers ---


def _find_period(blocks: List[Block]) -> Optional[StatementPeriod]:
    for b in blocks:
        m = PERIOD_RE.search(b.text())
        if m:
            return StatementPeriod(**{"from": m.group(1), "to": m.group(2)})
    return None


def _is_holdings_header(block: Block) -> bool:
    """Block has no ISIN and looks like a column-label row."""
    txt = block.text()
    if re.search(r"\b(IN[EF9][0-9A-Z]{8}\d)\b", txt, re.I):
        return False
    ltxt = txt.lower().replace("\n", " ").replace("\t\t", " ")
    if "isin" in ltxt and ("security" in ltxt or "scheme name" in ltxt):
        return True
    if "current" in ltxt and "bal" in ltxt and "market" in ltxt:
        return True
    return False


def _is_total_row(block: Block) -> bool:
    first = block.cells[0].text.strip().lower() if block.cells else ""
    return first in ("sub total", "total", "grand total")


# --- equity holdings row ---


def _parse_holdings_row(block: Block) -> Optional[Tuple[str, str, Decimal, Decimal, Decimal]]:
    """CDSL holdings row → `(isin, name, num_shares, price, value)`.

    Column layout (post-`HOLDING STATEMENT`):
      ISIN | Security | Current Bal | Frozen Bal | Pledge Bal |
      Pledge Setup Bal | Free Bal | Market Price | Value (`)

    A few rows have a leading '@' marker cell between ISIN and name
    (suspended issue notation). Rows with all-`--` quantity cells
    (rights entitlements that haven't been exercised) are still
    parsed — `_to_decimal` maps `--` to 0. We use position-based
    assignment, not the last-three-numerics heuristic, because some
    rows have only 2 numeric cells (price + value) when all balance
    columns are `--`."""
    if not block.cells:
        return None
    first = block.cells[0].text.strip()
    if not ISIN_RE.match(first):
        return None
    isin = first

    # Find the data-cell boundary: the first cell after ISIN whose
    # text is a number or `--`. Everything between ISIN and that cell
    # is part of the security name (PDF renderer sometimes splits
    # multi-line security names across several cells with different
    # x-positions).
    data_start = None
    for i in range(1, len(block.cells)):
        t = block.cells[i].text.strip()
        if _looks_numeric(t) or t in ("--", "-"):
            data_start = i
            break
    if data_start is None or len(block.cells) - data_start < 3:
        return None
    name = one_line(*(c.text for c in block.cells[1:data_start] if c.text.strip() != "@")) or None

    num_shares = _to_decimal(block.cells[data_start].text)
    price = _to_decimal(block.cells[-2].text)
    value = _to_decimal(block.cells[-1].text)
    return isin, name, num_shares, price, value


def _wrapped_isin(text: str) -> Optional[str]:
    """Recover a wrapped ISIN from a single cell and verify its ISO 6166 check digit."""
    joined = text.replace("-\n", "")
    if joined == text or not joined.isascii() or not ISIN_RE.fullmatch(joined):
        return None
    # Letters count as 10-35, then the Luhn check runs over the digits.
    digits = "".join(str(int(ch, 36)) for ch in joined)
    total = sum(sum(divmod(int(d) * (1 + i % 2), 10)) for i, d in enumerate(reversed(digits)))
    return joined if total % 10 == 0 else None


def _split_scheme_code(name: str) -> Tuple[Optional[str], str]:
    """Split ``'<CODE> - <Scheme Name>'`` into ``(code, scheme_name)``."""
    m = re.match(r"^\s*([A-Z0-9]+(?:-[A-Z0-9]+)*)\s+-\s+(.+)$", name)
    if m:
        return m.group(1), m.group(2).strip()
    m = re.match(r"^\s*([A-Z0-9]+)\s*-\s*(.+)$", name)
    if m:
        return m.group(1), m.group(2).strip()
    return None, name.strip()


def _find_mf_folio_without_isin(
    cells: list,
    scheme_meta: SchemeMeta,
) -> Optional[int]:
    """Locate the folio cell index when the ISIN cell was omitted."""
    known_folios = {
        meta["folio"] for entries in scheme_meta.values() for meta in entries if meta.get("folio")
    }
    for i in range(1, min(3, len(cells))):
        s = cells[i].text.strip()
        if i == 2:
            prev = cells[1].text.strip()
            if _PARTIAL_ISIN_RE.match(prev) or _looks_numeric(prev):
                return None
        if MF_FOLIO_RE.fullmatch(s) or s in known_folios:
            return i
    return None


def _normalise_scheme_name(name: str) -> str:
    """Lowercase alphanumeric tokens, sorted: the form names are compared in."""
    return " ".join(sorted(re.findall(r"[a-z0-9]+", name.lower())))


def _folio_agrees(meta: Dict[str, str], folio: Optional[str]) -> bool:
    """A folio printed on both the row and the entry must be the same."""
    return not (folio and meta.get("folio")) or meta["folio"] == folio


def _meta_for_missing_isin(
    entries: List[Dict[str, str]],
    scheme_name: str,
    folio: Optional[str],
) -> Optional[Dict[str, str]]:
    """The descriptive entry for a holdings row printed without an ISIN, or
    ``None``. Options or folios can share a scheme code (#169), so exactly one
    entry must agree on folio and print the same scheme name."""
    wanted = _normalise_scheme_name(scheme_name)
    matches = [
        m
        for m in entries
        if ISIN_RE.fullmatch(m.get("isin", ""))
        and _folio_agrees(m, folio)
        and _normalise_scheme_name(m.get("scheme_name", "")) == wanted
    ]
    return matches[0] if len(matches) == 1 else None


def _resolve_missing_mf_isin(
    name: Optional[str],
    folio: Optional[str],
    scheme_meta: SchemeMeta,
) -> Optional[str]:
    """Resolve an ISIN from the ``CODE - Scheme name`` prefix when missing from the row."""
    if not name:
        return None
    code, scheme_name = _split_scheme_code(name)
    if not code or not scheme_name:
        return None
    meta = _meta_for_missing_isin(scheme_meta.get(code, []), scheme_name, folio)
    if meta:
        return meta["isin"]
    return resolve_isin_by_amc_code(code, scheme_name)


def _ucc_for_row(
    entries: List[Dict[str, str]],
    isin: str,
    folio: Optional[str],
    scheme_name: str,
) -> Optional[str]:
    """UCC from the descriptive entry matching the row's ISIN (and folio).

    A shared scheme code must not hand one option's UCC to another (#169). A
    lone entry whose ISIN didn't parse is used only if its folio agrees and any
    scheme name it prints is the row's."""
    same = [m for m in entries if m.get("isin") == isin and _folio_agrees(m, folio)]
    if len(same) == 1:
        return same[0].get("ucc")
    if len(entries) == 1 and not ISIN_RE.fullmatch(entries[0].get("isin", "")):
        meta = entries[0]
        meta_name = meta.get("scheme_name", "")
        if _folio_agrees(meta, folio) and (
            not meta_name
            or _normalise_scheme_name(meta_name) == _normalise_scheme_name(scheme_name)
        ):
            return meta.get("ucc")
    return None


# --- MF holdings row (the `MUTUAL FUND UNITS HELD AS ON` section) ---


def _parse_mf_holdings_row(
    block: Block,
    scheme_meta: SchemeMeta,
    notes: Optional[List[str]] = None,
) -> Optional[MutualFund]:
    """MF holdings table row. Known templates:

    - **Full, with distribution-mode column (13 cells)**:
        name | ISIN | folio | ARN-or-DIRECT | units | NAV | invested
        | value | TER% | direct | commission | profit | return%

    - **Without distribution-mode column (7 cells)**:
        name | ISIN | folio | units | NAV | invested | value

    - **Reduced, with distribution-mode column (7 cells)**:
        name | ISIN | folio | ARN-or-DIRECT | units | NAV | value
        (no separate "invested / total cost" column)

    Discriminator: the cell two positions after the ISIN. In the
    distribution-mode layouts it carries an alphanumeric label
    (`ARN-####`, `DIRECT`, sometimes a folio-split fragment like
    `4/0`); otherwise it's the units value (a pure number).

    We then filter the cells after `data_start` to numeric tokens. The
    leading two are always units + NAV; the *current value* is the next
    column when it's the last one (reduced row) or the column after
    "invested" otherwise. A holdings statement always prints the
    current value, so when only three numerics survive we treat the
    third as the value (not the optional invested/cost column).
    """
    if len(block.cells) < 5:
        return None
    # Find the ISIN cell — usually cell 1. Only when no cell holds a
    # printed ISIN, look for one wrapped at a line-end hyphen.
    heads = [c.text.strip() for c in block.cells[:3]]
    isin_idx: Optional[int] = None
    isin: Optional[str] = None
    for i, s in enumerate(heads):
        if ISIN_RE.match(s):
            isin_idx, isin = i, s
            break
    else:
        # A wrapped name cell can also pass the check digit. The ISIN follows the name.
        for i in reversed(range(len(heads))):
            isin = _wrapped_isin(heads[i])
            if isin:
                isin_idx = i
                break

    if isin_idx is not None:
        name_end = isin_idx
        folio_idx = isin_idx + 1
    else:
        found_folio = _find_mf_folio_without_isin(block.cells, scheme_meta)
        if found_folio is None:
            return None
        folio_idx = found_folio
        name_end = folio_idx

    # Name is whatever precedes the ISIN (or folio when ISIN is omitted), joined.
    name = one_line(*(c.text for c in block.cells[:name_end])) or None

    # Folio = cell right after ISIN (`<digits>/<digits>` or just digits).
    folio = block.cells[folio_idx].text.strip() or None
    folio_end = folio_idx

    # A long folio wraps its tail into the NEXT cell:
    #   "910121125" | "82/0" | DIRECT | units | ...
    # The real folio "91012112582/0" is split across two cells. Splice
    # the `<digits>/<digits>` tail back on (no separator — the on-page
    # hyphen is just the wrap indicator); otherwise the folio is
    # truncated to its head and the tail is mistaken for the
    # distribution-mode column below.
    if folio and folio_idx + 1 < len(block.cells):
        tail = block.cells[folio_idx + 1].text.strip()
        if FOLIO_TAIL_RE.fullmatch(tail):
            folio = folio + tail
            folio_end = folio_idx + 1

    # Discriminate 13-cell (has ARN/DIRECT) vs 7-cell (no such column).
    # The distribution-mode discriminator is the cell right after the
    # folio (which may span two cells when it wrapped).
    disc_idx = folio_end + 1
    has_distrib_col = disc_idx < len(block.cells) and not _looks_numeric(block.cells[disc_idx].text)
    data_start = disc_idx + (1 if has_distrib_col else 0)
    numerics = [c.text.strip() for c in block.cells[data_start:] if _looks_numeric(c.text)]
    if len(numerics) < 3:
        return None

    if isin is None:
        isin = _resolve_missing_mf_isin(name, folio, scheme_meta)
        code, _ = _split_scheme_code(name or "")
        if isin is None:
            if notes is not None and code:
                notes.append(
                    f"CDSL MF holding with scheme code {code} printed no ISIN and "
                    "could not be identified; left out"
                )
            return None
        if notes is not None:
            notes.append(
                f"CDSL MF holding with scheme code {code} printed no ISIN; "
                f"inferred {isin} from the scheme code and name"
            )

    balance = _to_decimal(numerics[0])
    nav = _to_decimal(numerics[1])
    if len(numerics) >= 4:
        # units | NAV | invested | value | [TER, commission, profit, return]
        invested = _opt_decimal(numerics[2])
        value = _to_decimal(numerics[3])
    else:
        # Reduced row: units | NAV | value (no separate invested/cost).
        invested = None
        value = _to_decimal(numerics[2])
    pnl, ret = _resolve_cdsl_mf_pnl_returns(numerics, value, invested, has_distrib_col)

    # UCC from the descriptive entry for this row (scheme code is the name prefix).
    ucc = None
    if name:
        code, scheme_name = _split_scheme_code(name)
        if code:
            ucc = _ucc_for_row(scheme_meta.get(code, []), isin, folio, scheme_name)

    return MutualFund(
        name=name,
        isin=isin,
        balance=balance,
        nav=nav,
        value=value,
        total_cost=invested,
        ucc=ucc,
        folio=folio,
        pnl=pnl,
        **{"return": ret},
    )
