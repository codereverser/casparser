# Changelog

## Unreleased

### New

- **NAV and folio in the detailed gains CSV.** `{basename}-gains-detailed.csv`
  (`CapitalGainsReport.get_gains_csv_data()`) has three more columns at the end:
  `Purchase NAV`, `Sale NAV` and `Folio`. Existing columns keep their positions.
  (#109, #177)
- **Holdings CSV for NSDL/CDSL statements.** `read_cas_pdf(output="csv")` and
  the CLI's `-o file.csv` export one row per holding (`kind`: `equity`,
  `mutual_fund`, `bond` or `nps`) with its account, ISIN, units, price, value
  and, when printed, cost and profit/loss. The API used to fail with an
  `AttributeError`, and the CLI saved JSON in the `.csv` file. (#181, #183)
- **Older CDSL statements.** Statements without a `CAS ID:` line and page-2
  account summary (seen from 2017) are parsed. Their account balances are added
  up from the holdings, which `parse_warnings` says. Their accounts also get
  the holder name(s) from page 1's `Name/Joint Name(s)` field as
  name-only `owners` entries (`PAN: null`, as the statement prints no PAN).
  (#180, #182)

### Fixed

- **`read_cas_pdf(output="csv")` exports holdings for summary statements.** It
  always wrote the transactions CSV, which has no rows for a CAMS/KFintech
  SUMMARY statement. It now returns the summary CSV, as the CLI does.
  (#178)
- **Schedule 112A and quarterly gains include equity schemes without a type.**
  When a scheme's type is not known, it is worked out from its transactions.
  These two reports ignored that, so equity gains were missing from 112A and
  listed as debt in the quarterly split. Figures change for affected schemes.
  (#185)
- **CAMS/KFintech detailed: "Gift" in a scheme name is not a gift.** A switch or
  purchase whose description names a scheme such as `Children's Gift Fund` was
  classified as `GIFT_IN` or `GIFT_OUT`, so its gains were missing. (#184)
- **Gift counterparty folios keep their suffix.** `gift_folio` is now
  `12124203 / 63` when the statement prints it that way, matching the folio
  header; it was cut to `12124203`. (#179)
- **CAMS/KFintech: a hyphen at the end of a line is read as `-`.** It came out
  as the character U+FFFE in transaction descriptions and scheme names, which
  XML parsers reject. (#150, #186)
- **NSDL/CDSL: names that wrap at a hyphen are read correctly.** The hyphen came
  out as the control character U+0002 followed by a space; `LIMITED-` /
  `EQUITY SHARES` is now `LIMITED-EQUITY SHARES`. XML parsers reject the control
  character. (#150)

## 1.5.1

### Fixed

- **NSDL: demat accounts no longer vanish when text is drawn twice.** Some NSDL
  e-CAS PDFs draw every text run twice, the second copy shifted by about 1 pt
  like a shadow. The doubled account-type labels hid every demat account and
  its holdings. A copy of the same text within 1.5 pt is now dropped. (#172,
  #173)
- **NSDL: Sovereign Gold Bond holdings are read.** The `Sovereign Gold Bonds
  (SGB)` table is now parsed as bonds; its rows were dropped. (#172, #173)
- **KFintech detailed: `valuation.cost` is filled again.** KFintech prints
  `Total Cost Value : INR 500.00`; the `INR` stopped the amount from being read,
  so `cost` was `None` for every scheme. Regression in 1.0.0. (#175)
- **CAMS/KFintech detailed: very wide amounts and units read whole.** A number
  too wide for its column lost its leading digits or opening bracket to the
  description, so `(10,00,00,000.00)` came back positive and
  `1,00,00,00,000.00` as `0.00`. (#161, #176)
- **Summary statements: scheme-name digits no longer merge into Cost Value.**
  A scheme name ending in digits (e.g. `Option 12`) printed close to the Cost
  column could be read into a wide amount (`12,10,00,000.00` instead of
  `10,00,000.00`). A number now extends past its column only while its digits
  keep the number's own spacing and it stays a well-formed amount, so wide
  crore values still read whole. Regression in 1.5.0. (#170)
- **CDSL: holdings that share a scheme code no longer swap ISIN or UCC.** The
  Growth and IDCW options (or two folios) of one fund can share a scheme code.
  A row printed without an ISIN now takes one from the statement's scheme
  details only when exactly one entry matches its folio and prints the same
  scheme name, and the UCC comes from the entry matching the row's ISIN. An
  inferred ISIN is reported in `parse_warnings`. Regression in 1.5.0. (#169)
- **CDSL: the ISIN database fallback no longer guesses.** For a row with no
  ISIN, a scheme code that covers more than 5 ISINs, a weak name match, or a
  name that doesn't say which option it is (Payout vs Reinvestment) no longer
  picks the closest name. A row that can't be identified is left out, with a
  `parse_warnings` entry naming its scheme code.

## 1.5.0

### New

- **Transaction types for bonus units and transmission (CAMS/KFintech
  detailed).** `BONUS`, `TRANSMISSION_IN` and `TRANSMISSION_OUT` are chosen by
  description keyword and unit sign. Rows of these kinds were previously typed
  `PURCHASE` / `REDEMPTION`. (#153, #157)
- **`TransactionData.nav_derived`.** `True` when a detailed row printed no NAV
  or Price and `nav` was computed as `amount / units`; `False` everywhere else.
  `nav` itself is unchanged. (#155, #156)
- **CDSL balance check.** `NSDLCASData.parse_warnings` now flags a CDSL account
  whose parsed holdings don't add up to the balance printed on the statement,
  so a dropped holding no longer goes unnoticed. (#163, #167)

### Changed

- **Reversals in both directions.** A reversal that adds units back (e.g.
  KFintech's `Payment - Units Extinguished-Reversed`, `Unclaimed
  Redemption-Reversed`) is now `REVERSAL` instead of `PURCHASE`, and
  `...-Reversed` / `Trxn reversed based on Inst. from your Bank` rows are
  recognised as reversals. This replaces the 1.2.x choice of `PURCHASE` for
  restored units. (#157)
- **Capital gains** handles the new types:
  - Bonus units become a nil-cost lot dated on the allotment, so a later sale
    no longer fails with "FIFOUnits mismatch".
  - A `REVERSAL` that restores units cancels the earlier sale it undoes,
    instead of booking a sale plus a new lot.
  - A bounced SIP instalment worded as a reversal (`...Trxn reversed...`) no
    longer counts as a sale of the oldest units. Bounces with other wording
    (e.g. `Account Closed OR Transferred`) are still `REDEMPTION`.
  - Schemes with transmission are left out of realised gains and reported in
    `CapitalGainsReport.errors`, because the transmitted units carry the
    original holder's cost basis, which the statement doesn't show. (#157)

### Fixed

- **Summary amounts of ₹1 crore or more (CAMS/KFintech summary).** Wide values
  such as `1,00,00,000.00` no longer lose their leading digit, and the digit no
  longer ends up in the scheme name. (#159, #160)
- **CDSL statements with Hindi / regional-language labels.** `BO ID` headers
  that repeat the label in other languages are matched, so holdings are no
  longer assigned to the wrong account or dropped. (#162, #165)
- **CDSL mutual-fund holdings with a missing or wrapped ISIN.** An ISIN split
  across lines at a soft hyphen is rejoined, and a row printed without an ISIN
  is resolved from its scheme code and name instead of being dropped.
  (#163, #164, #167)
- **CDSL account summaries split across cells.** Account rows whose
  identifiers or broker names are split by PDF extraction are reassembled;
  broker names no longer collapse to a trailing word such as `LIMITED`. (#151)

### Dependencies

- `python-dateutil` 4.x is now allowed (`<5`).
- Tested with pydantic 2.14, pypdfium2 5.15 and python-dateutil 4.0. The JSON
  schemas in `schema/` follow pydantic 2.14, which no longer emits a regex
  `pattern` for decimal fields; the decimals are still serialised as strings.

### Note

- Parsed output for CAMS/KFintech detailed statements changes in this release:
  some rows move from `PURCHASE` / `REDEMPTION` to `REVERSAL`, `BONUS` or
  `TRANSMISSION_*`, and capital gains change for the affected schemes.
  Consumers that map every `TransactionType` value should add the new types.

## 1.4.1

### Hotfix

- **Pydantic serializer warnings on JSON export**

## 1.4.0

### New

- **Quarterly gains split (Schedule CG Section F).**
  `CapitalGainsReport.quarterly_gains(fy)` buckets realised gains by date of
  transfer into the five advance-tax installment windows (Upto 15/6, 16/6–15/9,
  16/9–15/12, 16/12–15/3, 16/3–31/3) per category (equity/debt × LTCG/STCG),
  matching the CAMS/KFin desktop gains statements. The Equity LTCG row uses the
  same per-lot taxable measure as Schedule 112A, so it reconciles with
  `generate_112a` exactly. The CLI prints one whole-rupee table per FY.
- **Schedule 112A consolidation for FY2025-26+.** The latest ITR utility
  accepts a single consolidated row for equity/units acquired after
  31-Jan-2018; after-2018 rows are now collapsed into one
  (`Name=CONSOLIDATED`, `ISIN=INNOTREQUIRD`) with grandfathered rows kept
  itemised, whole-rupee integers only, buy-side stamp duty folded into cost
  of acquisition, and the FY2024-25-specific "Share/Unit Transferred (1b)"
  column dropped for FY2025-26 onward.
- **Cost Inflation Index for FY2026-27** (384, CBDT Notification 85/2026).
- **Informational marker rows (CAMS/KFintech detailed).** Dated rows with no
  amount and no units — `***Registration of Nominee***`, address/KYC updates,
  `Transmission In`/`Transformation In` balance restatements — are now emitted
  as `MISC` transactions with `amount`/`units`/`nav` set to `null`, so the
  statement's full event trail survives parsing. Their wrapped continuation
  lines merge into the row's description like any other transaction.
  Stray dated footnote lines (no `***` prefix, no printed unit balance) are
  still skipped. (#118)
- **Folio holder name (CAMS/KFintech detailed).** `folios[].name` carries the
  holder's name as printed in each folio header, so multi-investor statements
  can associate each PAN with its holder instead of the statement addressee.
  `null` on older templates that don't print a per-folio name. (#145)

### Fixed

- **Wrapped transaction descriptions (CAMS/KFintech detailed).** A description
  too wide for the Transaction column wraps onto its own line in the PDF; the
  parser previously kept the first line only (e.g. dropping the
  `Instalment 5/18` tail from Switch-In/SIP rows). The continuation line is now
  appended to the transaction's description, and the row is re-classified on
  the merged text (a `Purchase` whose tail says `Instalment N/M` becomes
  `PURCHASE_SIP`), restoring pre-1.0 output. (#118)

### Note

- Parsed output for CAMS/KFintech DETAILED statements grows in this release:
  informational `MISC` rows are new, wrapped descriptions are longer, and some
  SIP purchases move from `PURCHASE` to `PURCHASE_SIP` on the merged text.
  Pipelines that diff casparser output across versions should expect these
  additive changes. Balance arithmetic and capital-gains numbers are
  unaffected.

## 1.3.0

### New

- **NPS holdings (CDSL).** `NSDLCASData.nps` carries National Pension System
  scheme holdings (scheme, fund manager, tier, asset class, units, NAV, value)
  plus PRAN and NPS-SP. CDSL, holdings-only. (#128)
- `NSDLCASData.parse_warnings` — non-fatal warnings for demat holdings whose
  numbers don't reconcile.

### Fixed

- NSDL demat holdings parsed by arithmetic (`units*nav≈value`) instead of
  hardcoded pixel columns; fixes wrong nav/value on layout-shifted statements.
- NSDL equities: same fix (`shares*price≈value`) + pledged sub-rows no longer
  parsed as separate holdings.
- CDSL mutual-fund profit/return assigned by `value-cost` identity, not
  position; fixes return% being reported as profit.

### Changed

- `CapitalGainsReport` is lazy-loaded, keeping `import casparser` lighter.
- Decimal money fields serialise consistently as JSON strings (models use
  `Decimal`, not `Decimal | float`).

## 1.2.1

### Fixed

- Fix mis-classification of STP (Systematic Transfer Plan) for
  Kfintech-serviced schemes. (discussion #141)

## 1.2.0

### New

- **Gift (inter-folio transfer) transactions.** Adds `GIFT_IN` / `GIFT_OUT`
  transaction types, classified on the `"gift"` keyword together with the units
  sign. Closes #134.
- **`TransactionData.gift_folio`.** Carries the counterparty folio named in a
  gift row's description, so a donor's statement can be linked to the donee's
  across two CAS files. `None` for all other transaction types.

### Fixed

- Gift row mistaken for a folio boundary.

## 1.1.0

### New

- **`CASData.parse_warnings`.** The CAMS/KFin DETAILED parser now reconciles each
  scheme's transactions against its printed running `Unit Balance` column — the
  statement's own checksum — and records a non-fatal warning on any
  discontinuity (`prev_balance + units != printed balance`) or closing-balance
  mismatch. A non-empty list means a transaction row was likely dropped or
  mis-parsed; the parse still returns, but that scheme's data should not be
  trusted blindly. The region-based header parser additionally warns when a
  scheme-header region is discarded without its `Opening Unit Balance` anchor
  (folio/AMC boundary, end of document, or an unparseable header) — previously
  such a scheme and all its transactions vanished silently. Warnings are printed
  by the CLI after a successful parse.
- **JSON Schemas for the output models.** `schema/CASData.schema.json` and
  `schema/NSDLCASData.schema.json` are generated from the Pydantic models
  (`scripts/generate_schema.py`); the README shape documentation was reworked
  around them.

### Fixed

- **Dividend reinvest misclassification.** `DIVIDEND_RE` carried an inline
  `(reinvest)*` group inside two lazy quantifiers that never backtracked to
  capture, so `"Reinvestment of IDCW @ Rs…"` and `"IDCW - Reinvest @ Rs…"` were
  classified as `DIVIDEND_PAYOUT`. Reinvest is now detected with a separate
  substring search.
- **Folio collisions across AMCs.** Folios were keyed by folio number alone, but
  folio numbers are RTA-scoped, not globally unique — two AMCs sharing one
  silently merged the second AMC's schemes into the first's folio. Now keyed by
  `(amc, folio_no)`.
- **Advisor-wrap header mis-parsed as a bogus `ARN` scheme.** A wrapped
  `(Advisor: ARN-xxxxx)` continuation line could anchor a spurious scheme whose
  RTA code parsed as `ARN`, splitting one holding into an empty stub plus a
  mis-coded duplicate.

### Changed

- **Scheme-header parsing rewritten as anchor-delimited regions.** The CAMS/KFin
  DETAILED parser no longer stitches headers by line-local proximity
  (`Y_BAND` / `consumed_below` lookahead). It accumulates the lines between the
  folio line (or the previous scheme's footer) and the next `Opening Unit
  Balance` into one region and parses fields from it once — bounded by the
  document's reliable single-line anchors, so it tolerates arbitrary header wrap
  distance and stitches headers across page breaks (which the old code could
  not). Output is compatible with 1.0.1; the only changes on the private corpus
  are cleaner scheme names (interleaved-ISIN IDCW names keep their
  `Payout` / `Reinvest` qualifier; leaked advisor / ISIN fragments are removed).

## 1.0.1

### New

- **Demat equity holdings now carry `symbol` + `exchange`.** NSDL/CDSL
  statements identify an equity by ISIN only, so `Equity` rows used to lack an
  exchange trading ticker. The NSE symbol + exchange are now backfilled from the
  ISIN database after parsing (`parsers._isin.batch_equity_symbols`,
  `_enrich_demat_equities`), mirroring the existing MF `amfi` / `type`
  enrichment — so a demat holding identified only by ISIN can be priced via a
  symbol-keyed feed. Unresolvable ISINs stay `None`. Requires
  `casparser-isin>=2026.6.9` (ships the symbol columns + `ISINDb.batch_isin_lookup`).

## 1.0.0

Major release. The parsing backend was rewritten from scratch on
[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) (Apache-2.0 /
BSD-3) and the four supported CAS issuers now each have a dedicated
parser tuned to their template family.

### Breaking changes

- **pdfminer.six and PyMuPDF backends removed.** `casparser.read_cas_pdf`
  no longer dispatches between them. The `mupdf` / `fast` extras in
  `pyproject.toml` are gone. The `--force-pdfminer` CLI flag and the
  `force_pdfminer=` kwarg on `read_cas_pdf` are kept as no-ops; the
  kwarg emits a `DeprecationWarning` and is otherwise ignored.
- **License simplified to pure MIT.** With the GPL/AGPL-licensed
  PyMuPDF dependency gone, the `licenses/` directory of GPL/AGPL
  copies has been removed. pypdfium2 is dual Apache-2.0 / BSD-3 and
  doesn't impose any copyleft obligation on users of casparser.
- **Minimum Python is now 3.11.** 3.9 / 3.10 classifiers dropped from
  `pyproject.toml`.
- **`CASData.investor_info` is now `Optional[InvestorInfo]`** (matches
  the `NSDLCASData.investor_info` shape that already existed). It is
  populated on every supported issuer, but consumers should still
  guard against the `None` case for unfamiliar templates.
- **Internal `casparser.process` package removed.** The two helpers
  downstream code still imports from it are now at
  `casparser.parsers._classify` (`get_parsed_scheme_name`,
  `get_transaction_type`) and `casparser.parsers._isin` (`isin_search`).

### New

- **Demat MF holdings now carry `amfi` + `type`.** NSDL/CDSL statements
  identify a mutual-fund holding by ISIN only, so `MutualFund` rows used
  to lack the AMFI code and scheme type that RTA (CAMS/KFin) `Scheme`
  rows have. Both are now backfilled from the ISIN database in a single
  batched lookup after parsing (`parsers._isin.batch_isin_metadata`), so
  the same fund parsed from a depository CAS and an RTA CAS reconciles on
  `amfi` / `type` when imported together. Unresolvable ISINs stay `None`.
- **First-class NSDL and CDSL parsers.** Drops the regex-on-text
  approach the 0.8 NSDL/CDSL code used; the new parsers consume
  structured `Block`/`Cell` records directly from `pypdfium2`. Several
  bugs the v0.8 NSDL/CDSL code shipped with are no longer in scope
  (misplaced-UCC-as-folio on NSDL MF Holdings, space-merged
  folio+units cells on CDSL, the silently-dropped NSDL HDFC
  subaccount on CDSL multi-account statements, `Optional[Decimal]`
  comma-strip miss in the `MutualFund` validator).
- **CAMS / KFin 2026 templates supported** out of the box. The newer
  CAMS SUMMARY template added an ISIN column the v0.8 regex didn't
  match; v1.0 parses all rows. The newer KFin SUMMARY template emits
  zero-balance schemes with single-space-separated trio cells that
  the v0.8 regex required `\t\t` between; v1.0 picks them up too.
- **AMC-header detection extended** to include the `Fund House`
  suffix. v0.8's regex only matched `Mutual Fund` / `MF` suffixes,
  so schemes from a few newer AMCs whose names end in `Fund House`
  ended up bucketed under the previous AMC.
- **ISIN / AMFI enrichment has a direct-ISIN fallback** path via
  `MFISINDb.direct_isin_lookup` for the case where multi-line
  `Registrar:` rendering corrupts the RTA token.
- **Schedule 112A column 1b** ("Share/Unit Transferred") is emitted
  for FY2024-25 onward, per the AY 2025-26 ITR utility template. The
  Finance (No. 2) Act 2024 split the equity-LTCG regime on
  23-Jul-2024; the 112A CSV now flags each transfer `BE`/`AE` against
  that date and splits an after-31-Jan-2018-acquired fund into
  separate rows when it was sold on both sides of the cutoff. Older
  FYs keep the 14-column layout their utility expects.
- **Cost Inflation Index extended to FY2025-26 (376)** and the
  FY2024-25 value corrected from `365` to the CBDT-notified `363`
  (the wrong value slightly mis-indexed debt-fund LTCG cost of
  acquisition for FY2024-25 sales).

### Fixed

- **CAMS SUMMARY `valuation.date` no longer mis-parses to year 201**
  (was a column-boundary bug — the NAVDate column treated as
  right-aligned with a 42pt width clipped the trailing year digit,
  then Pydantic mis-coerced the `01-Jan-201` string).
- **CDSL multi-account statements** (5+ demat accounts on one PDF) are
  now parsed correctly. Earlier the page-3+ scan only kicked in from
  page 8, dropping holdings sections that landed on pages 4-7.
- **CDSL MF holdings** rows with `DIRECT` (or any non-`ARN-XXXX`
  distribution-mode token) now correctly populate `pnl` and `return_`.
- **Leading-dot decimals** (`.196`, `-.5`) are now recognised as
  numeric by the NSDL / CDSL cell classifier. CDSL occasionally
  drops the leading zero on sub-unit balances; under the old regex
  those cells were mis-bucketed as text, shifting the row layout
  and producing a silent `Σholdings ≠ balance` mismatch.
- **KFin `... - Reversed` transaction rows** (e.g. the Franklin
  wound-up debt schemes' `Payment - Units Extinguished-Reversed`
  entries) had their units cell printed with cosmetic parentheses
  even though the semantic sign is the opposite of the original.
  A new running-balance cross-check in the CAMS / KFin DETAILED
  parser flips the sign (and matching amount) on any single-row
  mis-parse and reclassifies the transaction type via the
  positive-units branch of `get_transaction_type`. Acts as a
  self-validating safety net for the entire transaction stream,
  not just the Franklin case.
- **Failed-SIP `Payment not received` rows** are now classified as
  `REVERSAL` instead of `REDEMPTION`. These carry negative units (the
  provisional purchase is being undone) with a correct sign, so the
  running-balance validator leaves them untouched — only the
  description keyword distinguishes them, and it was missing from the
  reversal pattern. Misclassifying them as redemptions injected a
  phantom capital-gains event into the gains analysis.
- **Stamp-duty allocation on split lots.** When a single purchase
  lot is consumed across N disposals the `FIFOUnits.sell` re-queue
  carried the *full* original stamp duty on every remaining slice,
  so the proportional allocation re-claimed the same paid stamp
  on each disposal — total stamp claimed grew unboundedly with
  split depth. (Worked example: 300-unit lot with ₹1.25 stamp,
  split 100/100/100 → total claimed ₹2.29 vs ₹1.25 paid, an 84%
  over-claim that further widens for deeper splits.) The lot is
  now re-queued with the *unallocated remainder* (`purchase_tax -
  stamp_duty`), so the invariant `Σ(stamp_claimed) == stamp_paid`
  holds exactly across any number of partial consumptions. Section
  48 only permits deducting the stamp actually paid as a
  transfer expense, so the prior behaviour over-stated the
  deduction on Schedule 112A.
- **Soft-hyphen-wrapped tokens in NSDL / CDSL holdings.** Some CAS
  generators insert a `U+00AD` soft hyphen at the point where a long
  token (notably a 12-char ISIN) wraps across two display lines, e.g.
  `INF179K01<soft-hyphen>WN9`. The block/cell extractor now treats a trailing
  soft hyphen as a continuation marker (splicing the next fragment on
  with no separator) and strips any embedded soft hyphens, so the
  token is reconstructed intact. Previously the wrapped ISIN matched
  neither the anchored ISIN regex nor its leftover, and the holding
  was silently dropped. (Reconstruction works when the wrapped
  fragments fall in the same row block; ISINs split across blocks by
  a non-standard page scale are not covered.)

## 0.9.1 - 2026-06-02
- CDSL: parse holdings rows whose ISIN spans/wraps across multiple
  lines instead of silently dropping them (#129, thanks @mvineetmenon).
- CDSL: parse stock holdings rows where a long security name wraps so
  the line no longer begins with the ISIN — these equities were
  previously skipped entirely (#132 / #133, thanks @mvineetmenon).
- Classify failed-SIP `Payment not received` transactions as
  `REVERSAL` rather than `REDEMPTION`, so a reversed (unsettled)
  purchase no longer surfaces as a spurious redemption / capital-gains
  event (#131, thanks @rahulpatel135).
- Allow `pytest` 9.x in the dev/test dependency range (#126).

## 0.9.0 - 2026-05-22
- Add support for CDSL statements
- Drop support for Python 3.9 and 3.10; minimum supported version is now 3.11
- Support PyMuPDF >= 1.25 (1.27.x tested). Older `<1.25` pin removed.
- Bump `casparser-isin` to `>= 2026.5.1` (new DB format v2 with
  `sebi_category`/`last_seen` columns; ISIN-first lookup priority).
- Relax other dependency pins (click, colorama, rich, pdfminer.six).
- Fix `MutualFund.fix_float` pydantic validator so the aliased `return`
  field (Python attribute `return_`) also gets the comma-stripping
  treatment; previously NSDL MF folio rows with a return value of
  1 lakh or more would fail Decimal validation.
- Parser robustness fixes for PyMuPDF 1.25+ text extraction quirks
  (all superseded in 1.0.0 by the pypdfium2 rewrite, kept here for
  the historical record).

## 0.8.1 - 2025-09-21
- NSDL parser bug fixes

## 0.8.0 - 2025-02-26
- NSDL support: first version
- various bug fixes

## 0.7.4 - 2023-10-04
- (fix) fix broken scheme names

## 0.7.3 - 2023-09-26
- (new) Add support for parsing nominee details (available in `Folio.nominees`)
- (fix) fix empty PAN in certain cases

## 0.7.2 - 2023-09-19
- Bug fixes
  - Exclude short term capital gains (STCG) from 112A reports
  - Fix advisor code parsing

# 0.7.1 - 2023-09-06
- fix bug where long scheme names were getting truncated

## 0.7.0 - 2023-09-03
- update pydantic to v2

## 0.6.1 - 2023-04-04
- update CII data till FY2022-23
- bug fixes

## 0.6.0 - 2023-02-20
- use pydantic models for better data validation

## 0.5.5 - 2022-08-06
- bug fix with MuPDF parser

## 0.5.4 - 2022-02-01
- bug fix in CAS summary statement parser

## 0.5.3 - 2021-08-21
- support for generating csv files for capital gains in 112A format for income tax filing
- various bug fixes

## 0.5.2 - 2021-08-11
- fix crash while generating capital gains reports on dividend payout funds
- rework capital gains algorithm
- add `advisor` column in transactions csv
- various bug fixes

## 0.5.1 - 2021-07-21
- gains: PnL report
- support for migration of Franklin Templeton funds to CAMS RTA
- various bug fixes

## 0.5.0 - 2021-07-02
- Support for calculating capital gains from detailed CAS statements
- support for parsing Tax Deducted at Source (`TDS`) transactions

## 0.4.8 - 2021-06-27
- `REVERSAL` TransactionType to indicate reverted/rejected transactions
- convert all enums to strEnums for better readability [(#35)](https://github.com/codereverser/casparser/pull/35)
- fix issue with parsing multi-line transactions

## 0.4.7 - 2021-06-01

- Minor bug fixes in summary-statement parser.
- cli now uses [rich](http://rich.readthedocs.io/) for console output.
- Use poetry for dependency management and deployment.
- **BREAKING CHANGE**: Table output choices have been removed.
  `-s/--summary` is a flag and doesn't accept any additional arguments.
- Support for folios without PAN (#28).
- add support for new style dividend transactions after IDCW renaming.
- improved parser for transaction entries.

## 0.4.6 - 2021-04-04

- New `sort_transactions` option in `casparser.read_cas_pdf` (and `--sort` flag in CLI)
  to fix transactions (and balances) for schemes with non-chronological order.
- support negative balances in transactions

## 0.4.5 - 2021-03-20

- Support for segregated portfolio transactions [ credits: [abhishekjain-qb](https://github.com/abhishekjain-qb) ]

## 0.4.4 - 2021-02-07

- CSV output fixes
  - better csv output format for summary CAS statements.
  - option to output only summary information for detailed statements
    (`-s fancy_grid -o output.csv`)

## 0.4.3 - 2021-01-30

- ISIN, AMFI code mapping for schemes (**beta**)

## 0.4.2 - 2021-01-22

- fixes unicode issues in windows
- supports negative scheme balances
- better scheme name parsing
- fixes dividend transaction parsing


## 0.4.1 - 2021-01-13

- hotfix for parsing folios without KYC details

## 0.4.0 - 2021-01-08

- adds support for parsing summary statements from CAMS/KARVY (**beta**)
- minor bug fixes in CSV file generation

## 0.3.9 - 2021-01-01

- Support for classifying  transactions

## 0.3.8 - 2020-12-29

- Support for parsing folios without PAN/KYC details

## 0.3.7 - 2020-12-24

- Support for parsing dividend transactions

## 0.3.6 - 2020-12-21

- Support for parsing folios without advisor

## 0.3.5 - 2020-11-13

- Support for parsing scheme's latest nav
- Replaced `texttable` with `tabulate` for more cli output formats
- Added more test cases

## 0.3.4 - 2020-11-08

- Support for parsing scheme valuation
- Parser code refactor (transparent to user)

## 0.3.3 - 2020-10-31

- Added `balance` to Transaction
- Added test cases with travis-ci and codecov support
- minor bug fixes while parsing kfintech cas files

## 0.3.2 - 2020-10-29

- minor bug fixes

## 0.3.1 - 2020-10-26

- re-release 0.3.0 : Minor bug fix

## 0.3.0 - 2020-10-25

- **Breaking Change**: In order to preserve the order of entries, during format
  conversion to other data types like json., `folios` is a list instead of dict.
- Added a second parser based on [PyMuPDF](https://github.com/pymupdf/PyMuPDF) /
[MuPDF](https://mupdf.com/) - ~15-20x faster compared to pure-python pdfminer.
- Added AMC detection (accessible via `amc` property of folio)
- CLI summary now includes the number of transactions processed.

## 0.2.1 - 2020-10-23

- `read_cas_pdf` now supports more input types
- better cli summary output
- fixed investor info parsing where mobile numbers don't have country code
- updated dependencies

## 0.2.0 - 2020-10-15

- removed support for python versions <3.8
- Better investor info parser

## 0.1.2 - 2020-10-14

- Support for parsing investor info

## 0.1.1 - 2020-10-14

- Support for parsing folios without PAN

## 0.1.0 - 2020-10-11

- Initial release
