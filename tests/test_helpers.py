"""Unit tests for the small reusable helpers that survived v1.0:

- `casparser.parsers._classify.get_transaction_type`
- `casparser.parsers._classify.get_parsed_scheme_name`
- `casparser.parsers._isin.isin_search`
"""

from decimal import Decimal

import pytest

from casparser.enums import TransactionType
from casparser.parsers._classify import (
    extract_gift_folio,
    get_parsed_scheme_name,
    get_transaction_type,
)
from casparser.parsers._isin import isin_search
from casparser.parsers.cams_detailed import (
    DATE_CELL_RE,
    FOLIO_LINE_RE,
    _reconcile_balances,
)
from casparser.types import Scheme, SchemeValuation, TransactionData


def _is_folio_header(text: str) -> bool:
    """Mirror of the folio-header guard in `cams_detailed.parse`: a real
    folio header matches FOLIO_LINE_RE and is *not* a dated transaction row."""
    return bool("Folio No" in text and not DATE_CELL_RE.match(text) and FOLIO_LINE_RE.search(text))


def _scheme(open_bal, close_bal, rows):
    """Build a minimal Scheme from (units, balance) rows for reconciliation
    tests. `units`/`balance` may be None."""
    txns = [
        TransactionData(
            date="2021-01-%02d" % (i + 1),
            description="txn",
            units=u,
            balance=b,
            type=TransactionType.PURCHASE,
        )
        for i, (u, b) in enumerate(rows)
    ]
    return Scheme(
        scheme="Test Fund - Direct Growth",
        rta_code="T123",
        rta="CAMS",
        open=Decimal(open_bal),
        close=Decimal(close_bal),
        close_calculated=Decimal(close_bal),
        valuation=SchemeValuation(date="2021-12-31", nav=Decimal("10"), value=Decimal("0")),
        transactions=txns,
    )


class TestTransactionType:
    def test_basic_types(self):
        assert get_transaction_type("Redemption", Decimal("-100")) == (
            TransactionType.REDEMPTION,
            None,
        )
        assert get_transaction_type("Address updated", None) == (
            TransactionType.MISC,
            None,
        )
        assert get_transaction_type("***STT paid ***", None) == (
            TransactionType.STT_TAX,
            None,
        )
        assert get_transaction_type("***stamp duty***", None) == (
            TransactionType.STAMP_DUTY_TAX,
            None,
        )
        assert get_transaction_type("*** TDS on Above ***", None) == (
            TransactionType.TDS_TAX,
            None,
        )
        assert get_transaction_type(
            "Creation of units - Segregated portfolio",
            Decimal("1"),
        ) == (TransactionType.SEGREGATION, None)

    def test_gift(self):
        for description in (
            "Gifting of units-TO Folio No: 12345678901",
            "Gifting of units - From Folio No.87654321",
            "Gift of Units",
        ):
            assert get_transaction_type(description, Decimal(100))[0] == TransactionType.GIFT_IN
            assert get_transaction_type(description, Decimal(-100))[0] == TransactionType.GIFT_OUT

    def test_gift_in_scheme_name(self):
        for description, units, expected in (
            ("Switch Out - To HDFC Children's Gift Fund", -100, TransactionType.SWITCH_OUT),
            ("Switch In - From Children's Gift Fund", 100, TransactionType.SWITCH_IN),
            ("SIP Purchase - Child Care Gift Plan", 100, TransactionType.PURCHASE_SIP),
        ):
            assert get_transaction_type(description, Decimal(units))[0] == expected

    def test_unknown_zero_units(self):
        assert get_transaction_type("***Random text***", Decimal("0")) == (
            TransactionType.UNKNOWN,
            None,
        )

    def test_reversal(self):
        assert get_transaction_type(
            "Purchase SIPCheque Dishonoured - Instalment No 108",
            Decimal("-1"),
        ) == (TransactionType.REVERSAL, None)
        # A failed-SIP "payment not received" row carries negative units
        # but is a reversal of a provisional purchase, not a redemption.
        assert get_transaction_type(
            "SIP Purchase151/Payment not received from investor Banker Physical - Instalment No 1",
            Decimal("-1.365"),
        ) == (TransactionType.REVERSAL, None)

    def test_gifts(self):
        # Inter-folio gift transfers. Donor side carries negative units,
        # recipient side positive. Both CAMS/KFin punctuation variants
        # ("-TO Folio No:" and " - To Folio No.") must classify on the
        # "gift" keyword + units sign, not be mistaken for redemptions /
        # purchases. (issue #134)
        assert get_transaction_type(
            "Gifting of units-TO Folio No: 12345678901",
            Decimal("-4085.662"),
        ) == (TransactionType.GIFT_OUT, None)
        assert get_transaction_type(
            "Gifting of units - To Folio No.87654321",
            Decimal("-8224.686"),
        ) == (TransactionType.GIFT_OUT, None)
        # Recipient side — positive units, phrasing-agnostic.
        assert get_transaction_type(
            "Gifting of units-FROM Folio No: 12345678901",
            Decimal("4085.662"),
        ) == (TransactionType.GIFT_IN, None)

    def test_reversal_restoring_units(self):
        # A reversal that adds units back undoes an earlier row that
        # removed them; it is not a new purchase. "Reversed" counts as
        # the keyword for either sign. (issue #153)
        assert get_transaction_type(
            "Payment - Units Extinguished-Reversed",
            Decimal("171.447"),
        ) == (TransactionType.REVERSAL, None)
        assert get_transaction_type(
            "Payment - Units Extinguished-Reversed",
            Decimal("-171.447"),
        ) == (TransactionType.REVERSAL, None)

    def test_bonus(self):
        # Bonus units are allotted without a payment: positive units and
        # no amount or NAV (issue #88). Selling them is still a
        # redemption. (issue #153)
        assert get_transaction_type("Bonus", Decimal("9.954")) == (
            TransactionType.BONUS,
            None,
        )
        assert get_transaction_type("Redemption of Bonus Units", Decimal("-9.954")) == (
            TransactionType.REDEMPTION,
            None,
        )

    def test_transmission(self):
        # Units passed to a nominee or heir, by unit sign, even when the
        # description also says "Purchase". (issue #153)
        assert get_transaction_type(
            "Purchase Transmission In From F. No. 123456789012 On 17/02/2025",
            Decimal("20.000"),
        ) == (TransactionType.TRANSMISSION_IN, None)
        assert get_transaction_type("Transmission Out", Decimal("-20.000")) == (
            TransactionType.TRANSMISSION_OUT,
            None,
        )
        # Restatement marker rows without units stay MISC (issue #118).
        assert get_transaction_type("***Transmission of Folios***", None) == (
            TransactionType.MISC,
            None,
        )

    def test_stp(self):
        # Systematic Transfer Plan legs must classify as SWITCH_OUT (source,
        # negative units) / SWITCH_IN (target, positive units) regardless of
        # how the RTA words them. CAMS spells it out ("Systematic Transfer
        # Plan Switch …", already caught by the "switch" keyword); KFintech
        # prints it letter-spaced as "S T P In/Out", which previously fell
        # through to PURCHASE / REDEMPTION. (discussion #141)
        assert get_transaction_type(
            "Systematic Transfer Plan Switch Out - To SBI Small Cap Fund Dir Growth-",
            Decimal("-5.938"),
        ) == (TransactionType.SWITCH_OUT, None)
        assert get_transaction_type(
            "Systematic Transfer Plan Switch In - From SBI Liquid Fund Direct Growth-",
            Decimal("126.972"),
        ) == (TransactionType.SWITCH_IN, None)
        # KFintech, letter-spaced.
        assert get_transaction_type(
            "S T P Out (To Axis Mid Cap Fund - Direct Growth F.No:91064932471)",
            Decimal("-24.933"),
        ) == (TransactionType.SWITCH_OUT, None)
        assert get_transaction_type(
            "S T P In (From Axis Liquid Fund - Direct Growth F.No:91064932471)",
            Decimal("571.574"),
        ) == (TransactionType.SWITCH_IN, None)

    def test_sip_not_misread_as_stp(self):
        # A genuine SIP must stay PURCHASE_SIP — the STP detection must not
        # swallow "Systematic Investment" or the "SIP" token.
        assert get_transaction_type(
            "Systematic Investment-Instalment No 12",
            Decimal("10"),
        ) == (TransactionType.PURCHASE_SIP, None)

    def test_dividends(self):
        assert get_transaction_type(
            "IDCW Reinvestment @ Rs.2.00 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_REINVEST, Decimal("2.00"))
        assert get_transaction_type(
            "IDCW Reinvested @ Rs.0.0241 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_REINVEST, Decimal("0.0241"))
        assert get_transaction_type(
            "IDCW Paid @ Rs.0.06 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_PAYOUT, Decimal("0.06"))
        assert get_transaction_type(
            "Div. Reinvested @ Rs.0.0241 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_REINVEST, Decimal("0.0241"))
        # Regression: "reinvest" appearing before the IDCW/Div anchor, or
        # separated from it by punctuation, used to leak through as PAYOUT
        # because the inline `(reinvest)*` group never backtracked to capture.
        assert get_transaction_type(
            "Reinvestment of IDCW @ Rs.0.0241 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_REINVEST, Decimal("0.0241"))
        assert get_transaction_type(
            "IDCW - Reinvest @ Rs.0.06 per unit",
            Decimal("1"),
        ) == (TransactionType.DIVIDEND_REINVEST, Decimal("0.06"))


class TestFolioHeaderGuard:
    """A gift transaction names the destination folio in its description,
    so its row contains "Folio No:" and matches FOLIO_LINE_RE. It must not
    be treated as a folio boundary — doing so dropped the row and, when a
    scheme's own folio number was redacted/blank, the whole scheme. (#134)"""

    def test_genuine_folio_headers_match(self):
        assert _is_folio_header("Folio No: 12345678901 PAN: ABCDE1234F KYC: OK PAN: OK")
        assert _is_folio_header("Folio No: 12124203 / 63 KYC: OK")

    def test_gift_rows_are_not_folio_headers(self):
        # Both punctuation variants seen in CAMS/KFin statements.
        assert not _is_folio_header(
            "14-Nov-2025 Gifting of units-TO Folio No: 12345678901 "
            "(547,682.99) (4,085.662) 134.05 0.000"
        )
        assert not _is_folio_header(
            "20-Nov-2025 Gifting of units - To Folio No.87654321 "
            "(776,558.40) (8,224.686) 94.4180 0.000"
        )


class TestExtractGiftFolio:
    """The counterparty folio is pulled from a gift description for
    cross-CAS linking. Both RTA punctuations must parse. (#134)"""

    def test_kfin_colon(self):
        assert extract_gift_folio("Gifting of units-TO Folio No: 12345678901") == "12345678901"

    def test_cams_dot(self):
        assert extract_gift_folio("Gifting of units - To Folio No.87654321") == "87654321"

    def test_sub_account_suffix(self):
        assert extract_gift_folio("Gifting of units-TO Folio No: 12124203 / 63") == "12124203 / 63"
        assert extract_gift_folio("Gifting of units - From Folio No.87654321/0") == "87654321/0"

    def test_incoming(self):
        assert extract_gift_folio("Gifting of units-FROM Folio No: 99887766554") == "99887766554"

    def test_no_folio(self):
        assert extract_gift_folio("Purchase") is None
        assert extract_gift_folio("") is None


class TestParsedSchemeName:
    def test_passthrough(self):
        assert (
            get_parsed_scheme_name("Axis Long Term Equity Fund - Direct Growth")
            == "Axis Long Term Equity Fund - Direct Growth"
        )

    def test_trailing_whitespace(self):
        assert (
            get_parsed_scheme_name("Axis Bluechip Fund - Regular Growth ")
            == "Axis Bluechip Fund - Regular Growth"
        )

    def test_formerly_known_as_stripped(self):
        assert (
            get_parsed_scheme_name(
                "HSBC Corporate Bond Fund - Regular Growth "
                "(Formerly known as L&T Triple Ace Bond Fund - Growth)"
            )
            == "HSBC Corporate Bond Fund - Regular Growth"
        )

    def test_erstwhile_stripped(self):
        assert (
            get_parsed_scheme_name(
                "Bandhan ELSS Tax saver Fund-Growth-(Regular Plan)"
                "(erstwhile Bandhan Tax Advantage ELSS Fund-Growth-Regular Plan)"
            )
            == "Bandhan ELSS Tax saver Fund-Growth-(Regular Plan)"
        )

    def test_non_demat_stripped(self):
        assert (
            get_parsed_scheme_name(
                "Bandhan Liquid Fund-Growth-(Regular Plan) "
                "(erstwhile IDFC Cash Fund-Growth-Regular Plan) (Non-Demat) "
            )
            == "Bandhan Liquid Fund-Growth-(Regular Plan)"
        )


class TestReconcileBalances:
    def test_clean_scheme_has_no_warnings(self):
        # open 0; +100 -> 100; +50 -> 150; close 150. Fully reconciled.
        s = _scheme(0, "150", [(Decimal("100"), Decimal("100")), (Decimal("50"), Decimal("150"))])
        assert _reconcile_balances(s) == []

    def test_zero_unit_rows_are_skipped(self):
        # An STT row (no units) prints the unchanged balance — not a gap.
        s = _scheme(
            0,
            "100",
            [(Decimal("100"), Decimal("100")), (None, Decimal("100"))],
        )
        assert _reconcile_balances(s) == []

    def test_dropped_mid_row_is_flagged_once(self):
        # Rows print 100 then 300, but only +100 of units is recorded
        # between them — a ~100-unit row was dropped. Exactly one warning,
        # and it resyncs (no cascade onto the final row).
        s = _scheme(
            0,
            "300",
            [(Decimal("100"), Decimal("100")), (Decimal("100"), Decimal("300"))],
        )
        warns = _reconcile_balances(s)
        assert len(warns) == 1
        assert "discontinuity" in warns[0]

    def test_closing_mismatch_flagged_when_no_row_balance_exposes_it(self):
        # Final row carries units but no printed balance; computed running
        # (150) disagrees with the printed close (200) -> closing warning.
        s = _scheme(
            0,
            "200",
            [(Decimal("100"), Decimal("100")), (Decimal("50"), None)],
        )
        warns = _reconcile_balances(s)
        assert len(warns) == 1
        assert "closing unit balance mismatch" in warns[0]


class TestISINSearch:
    def test_kfintech_lookup(self):
        isin, amfi, scheme_type = isin_search(
            "Axis Long Term Equity Fund - Direct Growth",
            "KFINTECH",
            "128TSDGG",
        )
        assert isin == "INF846K01EW2"
        assert amfi == "120503"
        assert scheme_type == "EQUITY"

    def test_no_match(self):
        isin, amfi, scheme_type = isin_search("", "KARVY", "")
        assert isin is None
        assert amfi is None
        assert scheme_type is None


class TestBalanceSignFix:
    """Cover `_apply_balance_sign_fix`, the running-balance sign
    validator that catches cosmetic-parens sign mis-parses (notably
    the KFin Franklin `Payment - Units Extinguished-Reversed` rows
    whose parenthesised units cell hides a semantically positive
    value)."""

    @staticmethod
    def _scheme(open_, transactions):
        from casparser.types import Scheme, SchemeValuation

        return Scheme(
            scheme="dummy",
            rta="CAMS",
            rta_code="X",
            type="EQUITY",
            open=open_,
            close=Decimal(0),
            close_calculated=Decimal(0),
            valuation=SchemeValuation(date="1970-01-01", nav=Decimal(0), value=Decimal(0)),
            transactions=transactions,
        )

    @staticmethod
    def _txn(units, balance, desc="Payment", amount=None):
        from casparser.types import TransactionData

        return TransactionData(
            date="2021-03-30",
            description=desc,
            amount=amount,
            units=units,
            nav=Decimal("1"),
            balance=balance,
            type=TransactionType.REDEMPTION,
        )

    def test_flips_sign_when_balance_says_so(self):
        """Franklin-shaped row: parsed units have wrong sign, but
        running balance unambiguously requires the opposite. The
        validator must flip units (and amount) AND reclassify."""
        from casparser.parsers.cams_detailed import _apply_balance_sign_fix

        scheme = self._scheme(
            open_=Decimal("558.456"),
            transactions=[
                # Mis-parsed: units shown as -171.447 (parenthesised in
                # PDF), but balance jumps UP by 171.447 — so semantic
                # sign is positive.
                self._txn(
                    units=Decimal("-171.447"),
                    balance=Decimal("729.903"),
                    desc="Payment - Units Extinguished-Reversed",
                    amount=Decimal("-5126.75"),
                ),
            ],
        )
        _apply_balance_sign_fix(scheme)
        t = scheme.transactions[0]
        assert t.units == Decimal("171.447")
        assert t.amount == Decimal("5126.75")
        # Type must be re-derived from the flipped sign: positive units
        # restored by a reversal are a REVERSAL, not a new PURCHASE.
        assert t.type == TransactionType.REVERSAL
        # ... and as the enum itself, not its `.name` str — attribute
        # assignment bypasses pydantic validation, and a raw str trips
        # serializer warnings on JSON export.
        assert isinstance(t.type, TransactionType)
        # close_calculated reflects the corrected sum.
        assert scheme.close_calculated == Decimal("729.903")

    def test_no_op_when_sign_already_correct(self):
        """A vanilla negative-units redemption whose balance check
        succeeds must be left untouched (sign, amount, type)."""
        from casparser.parsers.cams_detailed import _apply_balance_sign_fix

        scheme = self._scheme(
            open_=Decimal("1000"),
            transactions=[
                self._txn(
                    units=Decimal("-100"),
                    balance=Decimal("900"),
                    desc="Redemption",
                    amount=Decimal("-3000"),
                ),
            ],
        )
        _apply_balance_sign_fix(scheme)
        t = scheme.transactions[0]
        assert t.units == Decimal("-100")
        assert t.amount == Decimal("-3000")
        assert t.type == TransactionType.REDEMPTION
        assert scheme.close_calculated == Decimal("900")

    def test_skips_rows_without_units_or_balance(self):
        """STT / Stamp / TDS rows have no units and don't change the
        running balance; the validator must skip them and carry the
        previous balance forward to the next checkable row."""
        from casparser.parsers.cams_detailed import _apply_balance_sign_fix

        scheme = self._scheme(
            open_=Decimal("1000"),
            transactions=[
                # Stamp duty: no units, balance unchanged
                self._txn(
                    units=None,
                    balance=Decimal("1000"),
                    desc="*** Stamp Duty ***",
                ),
                # Then a real (sign-correct) redemption
                self._txn(
                    units=Decimal("-100"),
                    balance=Decimal("900"),
                    desc="Redemption",
                ),
            ],
        )
        _apply_balance_sign_fix(scheme)
        # Stamp row untouched
        assert scheme.transactions[0].units is None
        # Redemption row sign correct — left alone
        assert scheme.transactions[1].units == Decimal("-100")
        assert scheme.transactions[1].type == TransactionType.REDEMPTION

    def test_leaves_row_untouched_when_neither_sign_matches(self):
        """If the printed balance disagrees with both +units and
        -units, the validator must leave the row alone — something
        else upstream is wrong and we can't tell which value to
        trust."""
        from casparser.parsers.cams_detailed import _apply_balance_sign_fix

        scheme = self._scheme(
            open_=Decimal("1000"),
            transactions=[
                # 1000 + 50 != 999, 1000 - 50 != 999 — both fail
                self._txn(
                    units=Decimal("50"),
                    balance=Decimal("999"),
                    desc="Mystery",
                ),
            ],
        )
        _apply_balance_sign_fix(scheme)
        t = scheme.transactions[0]
        assert t.units == Decimal("50")


class TestHolderNameLine:
    """Newer CAMS/KFin DETAILED templates print the folio holder's name
    on the line after `Folio No:`; `_looks_like_holder_name` is the
    guard that separates it from everything else that can occupy that
    slot — scheme lines (old format), dates, loads, KYC fragments. (#145)"""

    def test_names_match(self):
        from casparser.parsers.cams_detailed import _looks_like_holder_name

        assert _looks_like_holder_name("JOHN DOE")
        assert _looks_like_holder_name("John Doe")  # same template, other blocks
        assert _looks_like_holder_name("JOHN MICHAEL DOE")
        assert _looks_like_holder_name("DOE J M")
        assert _looks_like_holder_name("J M DOE")
        assert _looks_like_holder_name("MARY D'SOUZA")
        assert _looks_like_holder_name("Mary D'Souza")
        assert _looks_like_holder_name("JOHN DOE & JANE DOE")
        assert _looks_like_holder_name("  JOHN   DOE  ")  # stray spacing

    def test_non_names_rejected(self):
        from casparser.parsers.cams_detailed import _looks_like_holder_name

        # old-format: scheme line directly follows the folio line
        assert not _looks_like_holder_name(
            "128TSGPG-Axis Long Term Equity Fund - Growth - "
            "ISIN: INF846K01131(Advisor: ARN-12345) Registrar : CAMS"
        )
        assert not _looks_like_holder_name("Folio No: 12345678 / 0 PAN: ABCDE1234F")
        assert not _looks_like_holder_name("KYC: OK")
        assert not _looks_like_holder_name("Opening Unit Balance: 0.000")
        assert not _looks_like_holder_name("01-Jan-2021 To 31-Dec-2021")
        assert not _looks_like_holder_name("Entry Load - NIL. Exit Load - NIL")
        assert not _looks_like_holder_name("Nominee 1: JANE DOE")
        assert not _looks_like_holder_name("KFINTECH")  # RTA wrap line
        assert not _looks_like_holder_name("ARN-28283)")  # advisor wrap line
        assert not _looks_like_holder_name(
            "REGISTERED OFFICE MUMBAI INDIA CORPORATE PARK TOWER B FLOOR NINE UNIT FOUR"
        )  # >8 words
        assert not _looks_like_holder_name("TOTAL")  # single word
        assert not _looks_like_holder_name("")
        # transaction-column header directly after a page break
        assert not _looks_like_holder_name("Date Transaction Amount Units Price Unit")
        # mixed-case prose: not every word capitalized
        assert not _looks_like_holder_name("Units held as on date")


class TestFolioHolderNameParse:
    """End-to-end name capture through `cams_detailed.parse`, on a
    synthetic two-investor statement (new-format folios carry a name
    line, old-format folios don't). (#145)"""

    @staticmethod
    def _line(text: str, baseline: float):
        from casparser.parsers.extract import Char, Line

        chars = [
            Char(text=ch, x0=i * 5.0, y0=baseline, x1=i * 5.0 + 5.0, y1=baseline + 10.0)
            for i, ch in enumerate(text)
        ]
        return Line(page=1, baseline=baseline, chars=chars)

    def _parse(self, monkeypatch, text_lines):
        import casparser.parsers.cams_detailed as mod
        from casparser.parsers.extract import Page
        from casparser.types import InvestorInfo

        lines = [self._line(t, 800.0 - 12.0 * i) for i, t in enumerate(text_lines)]
        monkeypatch.setattr(mod, "extract_pages", lambda *a, **k: [Page(number=1, lines=lines)])
        monkeypatch.setattr(
            mod,
            "extract_cams_kfin_investor",
            lambda *a, **k: InvestorInfo(name="JOHN DOE", email="", address="", mobile=""),
        )
        return mod.parse("synthetic.pdf", "")

    SCHEME_LINE = (
        "128TSGPG-Axis Long Term Equity Fund - Growth - "
        "ISIN: INF846K01131(Advisor: ARN-12345) Registrar : CAMS"
    )

    def test_new_format_names_per_folio(self, monkeypatch):
        data = self._parse(
            monkeypatch,
            [
                "01-Jan-2021 To 31-Dec-2021",
                "Axis Mutual Fund",
                "Folio No: 11111111 / 0 PAN: AAAAA1111A KYC: OK PAN: OK",
                "JOHN DOE",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
                "Folio No: 22222222 / 0 PAN: BBBBB2222B KYC: OK PAN: OK",
                "JANE ROE",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
            ],
        )
        by_folio = {f.folio: f for f in data.folios}
        assert by_folio["11111111 / 0"].name == "JOHN DOE"
        assert by_folio["11111111 / 0"].PAN == "AAAAA1111A"
        assert by_folio["22222222 / 0"].name == "JANE ROE"
        assert by_folio["22222222 / 0"].PAN == "BBBBB2222B"

    def test_old_format_has_no_name(self, monkeypatch):
        # scheme line directly after the folio line — name stays None
        data = self._parse(
            monkeypatch,
            [
                "01-Jan-2021 To 31-Dec-2021",
                "Axis Mutual Fund",
                "Folio No: 33333333 / 0 PAN: CCCCC3333C KYC: OK PAN: OK",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
            ],
        )
        assert data.folios[0].name is None
        assert data.folios[0].PAN == "CCCCC3333C"

    def test_name_backfilled_from_later_folio_block(self, monkeypatch):
        # First occurrence misses the name (e.g. page-break junk ate the
        # window); the folio line repeats per scheme and the second
        # block's name must backfill the same Folio object.
        data = self._parse(
            monkeypatch,
            [
                "01-Jan-2021 To 31-Dec-2021",
                "Axis Mutual Fund",
                "Folio No: 44444444 / 0 PAN: DDDDD4444D KYC: OK PAN: OK",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
                "Folio No: 44444444 / 0 PAN: DDDDD4444D KYC: OK PAN: OK",
                "JOHN DOE",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
            ],
        )
        assert len(data.folios) == 1
        assert data.folios[0].name == "JOHN DOE"

    def test_nominee_not_mistaken_for_holder(self, monkeypatch):
        # Nominee line right after the folio line (no holder name printed)
        # must not be captured — it carries a header marker.
        data = self._parse(
            monkeypatch,
            [
                "01-Jan-2021 To 31-Dec-2021",
                "Axis Mutual Fund",
                "Folio No: 55555555 / 0 PAN: EEEEE5555E KYC: OK PAN: OK",
                "Nominee 1: JANE DOE  Nominee 2:  Nominee 3:",
                self.SCHEME_LINE,
                "Opening Unit Balance: 0.000",
                "Closing Unit Balance: 0.000",
            ],
        )
        assert data.folios[0].name is None


class TestReadCasPdfCsvOutput:
    """`read_cas_pdf(output="csv")` follows the statement type, like the CLI."""

    @staticmethod
    def _parsed(cas_type):
        from casparser.enums import FileType
        from casparser.types import CASData, Folio, InvestorInfo, StatementPeriod

        scheme = Scheme(
            scheme="Test Fund - Growth",
            rta_code="TF1",
            rta="CAMS",
            isin="INF000000001",
            open=Decimal("0"),
            close=Decimal("10"),
            close_calculated=Decimal("10"),
            valuation=SchemeValuation(date="2021-03-31", nav=Decimal("12"), value=Decimal("120")),
            transactions=[],
        )
        return CASData(
            statement_period=StatementPeriod(**{"from": "2021-01-01", "to": "2021-03-31"}),
            folios=[Folio(folio="123", amc="Test AMC", schemes=[scheme])],
            investor_info=InvestorInfo(name="A", email="a@b.c", address="x", mobile="1"),
            cas_type=cas_type,
            file_type=FileType.CAMS,
        )

    def _read(self, monkeypatch, cas_type):
        import casparser.parsers as parsers
        from casparser.enums import FileType

        data = self._parsed(cas_type)
        monkeypatch.setattr(
            parsers, "_open_document", lambda *a, **k: type("D", (), {"close": lambda s: None})()
        )
        monkeypatch.setattr(parsers, "detect_file_type", lambda *a, **k: FileType.CAMS)
        monkeypatch.setattr(parsers, "detect_cas_type", lambda *a, **k: cas_type)
        import casparser.parsers.cams_detailed as cams_detailed
        import casparser.parsers.cams_summary as cams_summary

        monkeypatch.setattr(cams_summary, "parse", lambda *a, **k: data)
        monkeypatch.setattr(cams_detailed, "parse", lambda *a, **k: data)
        return parsers.read_cas_pdf("ignored.pdf", "pw", output="csv")

    def test_summary_statement_exports_holdings(self, monkeypatch):
        from casparser.enums import CASFileType

        out = self._read(monkeypatch, CASFileType.SUMMARY)
        assert "Test Fund - Growth" in out
        assert out.splitlines()[0].startswith("amc,folio,advisor")

    def test_detailed_statement_exports_transactions(self, monkeypatch):
        from casparser.enums import CASFileType

        out = self._read(monkeypatch, CASFileType.DETAILED)
        assert out.splitlines()[0].startswith("amc,folio,pan,scheme")

    @pytest.mark.parametrize("issuer", ["NSDL", "CDSL"])
    def test_demat_statement_exports_holdings(self, monkeypatch, issuer):
        import casparser.parsers as parsers
        from casparser.enums import FileType
        from casparser.parsers import cdsl, nsdl

        data = _demat_statement(issuer)
        doc = type("D", (), {"close": lambda s: None})()
        monkeypatch.setattr(parsers, "_open_document", lambda *a, **k: doc)
        monkeypatch.setattr(parsers, "detect_file_type", lambda *a, **k: FileType[issuer])
        monkeypatch.setattr(nsdl, "parse_nsdl", lambda *a, **k: data)
        monkeypatch.setattr(cdsl, "parse_cdsl", lambda *a, **k: data)
        header, row = parsers.read_cas_pdf("ignored.pdf", "pw", output="csv").splitlines()
        assert header.startswith("account_type,account_name")
        assert row.startswith("CDSL,Demo Broker,,,equity,Demo Ltd,INE000A01010")


def _demat_statement(issuer):
    from casparser.types import (
        DematAccount,
        Equity,
        InvestorInfo,
        NSDLCASData,
        StatementPeriod,
    )

    equity = Equity(name="Demo Ltd", isin="INE000A01010", num_shares=10, price=100, value=1000)
    account = DematAccount(
        name="Demo Broker",
        type="CDSL",
        folios=0,
        balance=1000,
        owners=[],
        equities=[equity],
        mutual_funds=[],
    )
    return NSDLCASData(
        accounts=[account],
        statement_period=StatementPeriod(**{"from": "01-Nov-2026", "to": "30-Nov-2026"}),
        investor_info=InvestorInfo(name="A", email="a@b.c", address="x", mobile="1"),
        file_type=issuer,
    )


class TestCliDematOutput:
    """`-o` on an NSDL/CDSL statement saves the format its extension names."""

    @staticmethod
    def _run(monkeypatch, tmp_path, name, *extra):
        from click.testing import CliRunner

        import casparser.cli as cli_mod

        data = _demat_statement("CDSL")
        monkeypatch.setattr(cli_mod, "read_cas_pdf", lambda *a, **k: data)
        pdf, out = tmp_path / "cas.pdf", tmp_path / name
        pdf.touch()
        return CliRunner().invoke(cli_mod.cli, [str(pdf), "-p", "pw", "-o", str(out), *extra]), out

    @pytest.mark.parametrize("extra", [[], ["-s"]])
    def test_csv_holds_the_holdings(self, monkeypatch, tmp_path, extra):
        result, out = self._run(monkeypatch, tmp_path, "out.csv", *extra)
        assert result.exit_code == 0
        header, row = out.read_text().splitlines()
        assert header.startswith("account_type,account_name")
        assert "Demo Ltd" in row

    def test_json_is_saved(self, monkeypatch, tmp_path):
        result, out = self._run(monkeypatch, tmp_path, "out.json")
        assert result.exit_code == 0
        assert out.read_text().startswith('{"accounts":')
