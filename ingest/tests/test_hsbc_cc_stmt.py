"""TDD test suite for HSBC Taiwan credit card monthly PDF statement (`hsbc_cc_stmt`),
reconciler manual-split / same-bank provisional matching, and OCR-uncertain auto-lock guard.

All fixtures are 100% synthetic and anonymized (zero PII).
"""

from __future__ import annotations

from decimal import Decimal
import io
import pytest

from finance_ingest.auto_lock import classify_and_evaluate_auto_lock
from finance_ingest.config import ClassificationRule, RulesConfig
from finance_ingest.keychain import InvalidPdfPasswordError
from finance_ingest.parsers.base import ParsedTransaction
from finance_ingest.reconciler import ExistingExpense, reconcile_source
from finance_ingest.router import route_gmail_message


# ---------------------------------------------------------------------------
# 1. Gmail routing tests
# ---------------------------------------------------------------------------

def test_router_routes_hsbc_credit_card_estatement_sender() -> None:
    route = route_gmail_message(
        "HSBC Taiwan <cards@estatements.hsbc.com.tw>",
        "115年09月滙豐旅人無限卡信用卡帳單",
        [],
    )
    assert route == "hsbc_cc_stmt"


def test_router_keeps_hsbc_banking_statement_separate() -> None:
    route = route_gmail_message(
        "HSBC <hsbc@notification.hsbc.com.tw>",
        "滙豐(台灣)銀行電子對帳單通知",
        [],
    )
    assert route == "hsbc_stmt"


# ---------------------------------------------------------------------------
# 2. Structured HSBC CC statement parser tests (happy path + edge cases)
# ---------------------------------------------------------------------------

def test_parse_hsbc_cc_stmt_structured_happy_path_and_checksum() -> None:
    from finance_ingest.parsers.hsbc import OcrTextBox, parse_hsbc_cc_stmt_structured

    # Synthetic statement: prev_bal 50,000, auto-debit -50,000, refund -1,200,
    # 2 normal charges (3,500 + 2,400 FX), 1 zero-TWD fee (0) -> printed due = 4,700
    raw_rows = [
        {"page": 2, "y_mid": 100.0, "tx_mmdd": "08/10", "post_mmdd": "08/10", "fx_raw": "", "amount": Decimal("-50000"), "section": "payment_or_adj"},
        {"page": 2, "y_mid": 120.0, "tx_mmdd": "08/12", "post_mmdd": "08/14", "fx_raw": "", "amount": Decimal("-1200"), "section": "payment_or_adj"},
        {"page": 2, "y_mid": 200.0, "tx_mmdd": "08/15", "post_mmdd": "08/17", "fx_raw": "", "amount": Decimal("3500"), "section": "charge"},
        {"page": 2, "y_mid": 220.0, "tx_mmdd": "08/18", "post_mmdd": "08/20", "fx_raw": "JPN JPY 12,000.00 08/18", "amount": Decimal("2400"), "section": "charge"},
        {"page": 2, "y_mid": 240.0, "tx_mmdd": "08/18", "post_mmdd": "08/20", "fx_raw": "", "amount": Decimal("0"), "section": "charge"},
    ]
    ocr_boxes = [
        OcrTextBox(page=2, y_mid=100.0, x_left=120.0, x_right=260.0, text="自動扣款繳款"),
        OcrTextBox(page=2, y_mid=120.0, x_left=120.0, x_right=260.0, text="RefundGlobalblue"),
        OcrTextBox(page=2, y_mid=200.0, x_left=120.0, x_right=260.0, text="A PE 測試咖啡廳TAIPEI TW"),
        OcrTextBox(page=2, y_mid=220.0, x_left=120.0, x_right=260.0, text="SYNTHETIC TOKYO HOTEL"),
        OcrTextBox(page=2, y_mid=240.0, x_left=120.0, x_right=260.0, text="國外交易手續費SYNTHETIC"),
    ]

    res = parse_hsbc_cc_stmt_structured(
        rows=raw_rows,
        ocr_boxes=ocr_boxes,
        stmt_ym="2026-08",
        prev_bal=Decimal("50000"),
        printed_bill_due=Decimal("4700"),
        card_last4="9999",
        owner="PY",
    )

    assert res.parser_id == "hsbc_cc_stmt"
    assert res.statement_period == "2026-08"
    assert res.checksum_ok is True
    assert len(res.checksums) == 1
    assert res.checksums[0].expected_total == Decimal("4700")
    assert res.checksums[0].computed_total == Decimal("4700")

    # Auto-debit payment (-50000) and zero-TWD fee (0) are excluded; refund (-1200) + 2 charges kept = 3 txs
    assert len(res.transactions) == 3
    amts = [t.amount for t in res.transactions]
    assert amts == [Decimal("-1200"), Decimal("3500"), Decimal("2400")]
    assert res.transactions[0].store_name == "RefundGlobalblue"
    assert res.transactions[1].store_name == "APE 測試咖啡廳TAIPEI TW"
    assert res.transactions[2].fx_original == {"currency": "JPY", "amount": 12000.0, "raw": "JPN JPY 12,000.00 08/18"}
    assert all(t.bank == "滙豐銀行" and t.source_type == "cc_stmt" and t.account_or_card_last4 == "9999" for t in res.transactions)


def test_parse_hsbc_cc_stmt_year_rollover_and_ocr_uncertain_flag() -> None:
    from finance_ingest.parsers.hsbc import parse_hsbc_cc_stmt_structured

    raw_rows = [
        {"page": 2, "y_mid": 150.0, "tx_mmdd": "12/29", "post_mmdd": "01/02", "fx_raw": "", "amount": Decimal("500"), "section": "charge"},
    ]
    res = parse_hsbc_cc_stmt_structured(
        rows=raw_rows,
        ocr_boxes=[],  # simulate OCR missing merchant text
        stmt_ym="2026-01",
        prev_bal=Decimal("0"),
        printed_bill_due=Decimal("500"),
        card_last4="9999",
        owner="PY",
    )
    assert res.checksum_ok is True
    assert len(res.transactions) == 1
    tx = res.transactions[0]
    assert tx.date == "2025-12-29"
    assert tx.posting_date == "2026-01-02"
    assert tx.raw_flags.get("ocr_uncertain") is True
    assert "未辨識" in tx.store_name


def test_parse_hsbc_cc_stmt_detects_checksum_mismatch() -> None:
    from finance_ingest.parsers.hsbc import parse_hsbc_cc_stmt_structured

    raw_rows = [
        {"page": 2, "y_mid": 150.0, "tx_mmdd": "08/15", "post_mmdd": "08/17", "fx_raw": "", "amount": Decimal("500"), "section": "charge"},
    ]
    res = parse_hsbc_cc_stmt_structured(
        rows=raw_rows,
        ocr_boxes=[],
        stmt_ym="2026-08",
        prev_bal=Decimal("0"),
        printed_bill_due=Decimal("999"),
        card_last4="9999",
        owner="PY",
    )
    assert res.checksum_ok is False


def test_parse_hsbc_cc_stmt_pdf_bytes_wrong_password_raises() -> None:
    from pypdf import PdfWriter
    from finance_ingest.parsers.hsbc import parse_hsbc_cc_stmt_pdf_bytes

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("CORRECT_PWD")
    buf = io.BytesIO()
    writer.write(buf)

    with pytest.raises(InvalidPdfPasswordError):
        parse_hsbc_cc_stmt_pdf_bytes(
            buf.getvalue(),
            password="WRONG_PWD",
            owner="PY",
            ocr_provider=lambda _b, _p: [],
        )


# ---------------------------------------------------------------------------
# 3. Reconciler tests: manual split match, manual 1-to-1, same-bank provisional, cross-bank isolation
# ---------------------------------------------------------------------------

def test_reconciler_cc_stmt_matches_combined_manual_expense_without_duplicate() -> None:
    existing = [
        ExistingExpense(
            id="exp-manual-combined",
            date="2026-04-02",
            store_name="合成診所合併帳",
            amount=Decimal("120000"),
            paid_by="PY",
            reconciliation_status="none",
            is_reviewed=True,
            einvoice_id=None,
            metadata={},
        )
    ]
    txs = [
        ParsedTransaction(
            date="2026-04-02",
            posting_date="2026-04-03",
            store_name="合成診所分院A",
            amount=Decimal("100000"),
            source_type="cc_stmt",
            bank="滙豐銀行",
            account_or_card_last4="9999",
        ),
        ParsedTransaction(
            date="2026-04-02",
            posting_date="2026-04-03",
            store_name="合成診所分院B",
            amount=Decimal("20000"),
            source_type="cc_stmt",
            bank="滙豐銀行",
            account_or_card_last4="9999",
        ),
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-04",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.inserts) == 0
    assert len(plan.reconciles) == 2
    assert all(r["target_expense_id"] == "exp-manual-combined" for r in plan.reconciles)
    assert all(r["new_amount"] is None for r in plan.reconciles)


def test_reconciler_cc_stmt_matches_single_manual_expense_same_amount() -> None:
    existing = [
        ExistingExpense(
            id="exp-manual-one",
            date="2026-07-02",
            store_name="手動寢具備註",
            amount=Decimal("5000"),
            paid_by="PY",
            reconciliation_status="none",
            is_reviewed=True,
            einvoice_id=None,
            metadata={},
        )
    ]
    txs = [
        ParsedTransaction(
            date="2026-07-02",
            posting_date="2026-07-04",
            store_name="APE 測試商城寢具",
            amount=Decimal("5000"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        )
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-07",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.inserts) == 0
    assert len(plan.reconciles) == 1
    assert plan.reconciles[0]["target_expense_id"] == "exp-manual-one"
    assert plan.reconciles[0]["new_amount"] is None


def test_reconciler_cc_stmt_matches_same_bank_provisional_despite_ocr_language_diff() -> None:
    existing = [
        ExistingExpense(
            id="exp-prov-hsbc",
            date="2026-06-15",
            store_name="SYNTHETIC COFFEE CO",
            amount=Decimal("320"),
            paid_by="PY",
            reconciliation_status="provisional",
            is_reviewed=False,
            einvoice_id=None,
            metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant"},
        )
    ]
    txs = [
        ParsedTransaction(
            date="2026-06-15",
            posting_date="2026-06-17",
            store_name="APE 合成咖啡館台北店",
            amount=Decimal("320"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        )
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-06",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.inserts) == 0
    assert len(plan.reconciles) == 1
    assert plan.reconciles[0]["target_expense_id"] == "exp-prov-hsbc"


def test_reconciler_cc_stmt_never_falsely_merges_other_bank_statement_row() -> None:
    existing = [
        ExistingExpense(
            id="exp-taishin-149",
            date="2026-06-12",
            store_name="測試超商",
            amount=Decimal("149"),
            paid_by="PY",
            reconciliation_status="statement_only",
            is_reviewed=True,
            einvoice_id=None,
            metadata={"bank": "台新銀行", "parser_id": "taishin_cc_stmt"},
        )
    ]
    txs = [
        ParsedTransaction(
            date="2026-06-12",
            posting_date="2026-06-13",
            store_name="國外交易手續費SYNTHETIC",
            amount=Decimal("149"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        )
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-06",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.reconciles) == 0
    assert len(plan.inserts) == 1


# ---------------------------------------------------------------------------
# 4. Auto-lock guard test for OCR-uncertain items
# ---------------------------------------------------------------------------

def test_auto_lock_blocks_ocr_uncertain_even_under_amount_cap() -> None:
    cats = [{"id": "cat-fee", "name": "雜項"}]
    rules = RulesConfig(
        classification_rules=[
            ClassificationRule(pattern="國外交易手續費", category="雜項", paid_for="Both"),
        ]
    )
    txs = [
        {
            "date": "2026-07-12",
            "store_name": "國外交易手續費（依版面位置推定）",
            "amount": 50.0,
            "currency": "TWD",
            "paid_by": "PY",
            "paid_for": "Both",
            "is_reviewed": False,
            "is_duplicate": False,
            "is_dismissed": False,
            "metadata": {"ocr_uncertain": True},
        }
    ]
    out = classify_and_evaluate_auto_lock(
        txs,
        rules=rules,
        categories=cats,
        goals=[],
        db_rules=[],
        confirmed_recurring=[],
    )
    assert out[0]["is_reviewed"] is False
    assert out[0]["metadata"].get("auto_approve_blocked_reason") == "ocr_uncertain"


def test_parse_hsbc_cc_stmt_excludes_post_date_column_and_adjacent_line_bleed() -> None:
    from finance_ingest.parsers.hsbc import OcrTextBox, parse_hsbc_cc_stmt_structured

    raw_rows = [
        {"page": 2, "y_mid": 148.0, "tx_mmdd": "10/22", "post_mmdd": "10/28", "fx_raw": "", "amount": Decimal("500"), "section": "charge"},
        {"page": 2, "y_mid": 154.5, "tx_mmdd": "10/22", "post_mmdd": "10/28", "fx_raw": "", "amount": Decimal("600"), "section": "charge"},
    ]
    ocr_boxes = [
        # Posting date column at x_left=95.1 (must NOT bleed into merchant name)
        OcrTextBox(page=2, y_mid=148.0, x_left=95.1, x_right=121.4, text="10/28"),
        OcrTextBox(page=2, y_mid=147.5, x_left=136.0, x_right=300.0, text="SYNTHETIC SHOP ONE"),
        OcrTextBox(page=2, y_mid=154.5, x_left=95.1, x_right=121.4, text="10/28"),
        OcrTextBox(page=2, y_mid=154.2, x_left=136.0, x_right=300.0, text="SYNTHETIC SHOP TWO"),
    ]
    res = parse_hsbc_cc_stmt_structured(
        rows=raw_rows,
        ocr_boxes=ocr_boxes,
        stmt_ym="2026-11",
        prev_bal=Decimal("0"),
        printed_bill_due=Decimal("1100"),
        card_last4="9999",
        owner="PY",
    )
    assert len(res.transactions) == 2
    assert res.transactions[0].store_name == "SYNTHETIC SHOP ONE"
    assert res.transactions[1].store_name == "SYNTHETIC SHOP TWO"


def test_reconciler_cc_stmt_matches_same_day_exact_provisional_with_adjacent_days() -> None:
    existing = [
        ExistingExpense(
            id="exp-park-d1",
            date="2026-11-02",
            store_name="LPEPI*TESTPARKING",
            amount=Decimal("20"),
            paid_by="PY",
            reconciliation_status="provisional",
            is_reviewed=False,
            einvoice_id=None,
            metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant"},
        ),
        ExistingExpense(
            id="exp-park-d2",
            date="2026-11-03",
            store_name="LPEPI*TESTPARKING",
            amount=Decimal("20"),
            paid_by="PY",
            reconciliation_status="provisional",
            is_reviewed=False,
            einvoice_id=None,
            metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant"},
        ),
    ]
    txs = [
        ParsedTransaction(
            date="2026-11-02",
            posting_date="2026-11-06",
            store_name="連支*合成停車公司",
            amount=Decimal("20"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        ),
        ParsedTransaction(
            date="2026-11-03",
            posting_date="2026-11-09",
            store_name="連支*合成停車公司",
            amount=Decimal("20"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        ),
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-11",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.inserts) == 0
    assert len(plan.reconciles) == 2
    assert {r["target_expense_id"] for r in plan.reconciles} == {"exp-park-d1", "exp-park-d2"}


def test_reconciler_cc_stmt_matches_generic_provisional_1twd_and_cjk_invoice() -> None:
    existing = [
        ExistingExpense(
            id="exp-generic-prov",
            date="2026-09-05",
            store_name="網路刷卡",
            amount=Decimal("399"),
            paid_by="PY",
            reconciliation_status="provisional",
            is_reviewed=False,
            einvoice_id=None,
            metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant"},
        ),
        ExistingExpense(
            id="exp-inv-cjk",
            date="2026-08-03",
            store_name="合成停車興業股份有限公司北區公園營業處",
            amount=Decimal("30"),
            paid_by="PY",
            reconciliation_status="invoice_only",
            is_reviewed=False,
            einvoice_id="AA12345678",
            metadata={},
        ),
    ]
    txs = [
        ParsedTransaction(
            date="2026-09-04",
            posting_date="2026-09-05",
            store_name="APE SYNTHETIC RIDE",
            amount=Decimal("400"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        ),
        ParsedTransaction(
            date="2026-08-03",
            posting_date="2026-08-06",
            store_name="APE 合成車旅北區公園",
            amount=Decimal("30"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        ),
        ParsedTransaction(
            date="2026-08-03",
            posting_date="2026-08-06",
            store_name="APE 測試超商",
            amount=Decimal("30"),
            source_type="cc_stmt",
            bank="滙豐銀行",
        ),
    ]
    plan = reconcile_source(
        parser_id="hsbc_cc_stmt",
        owner="PY",
        period_or_ext="2026-09",
        transactions=txs,
        existing_expenses=existing,
        rules=RulesConfig(),
    )
    assert len(plan.reconciles) == 2
    assert {r["target_expense_id"] for r in plan.reconciles} == {"exp-generic-prov", "exp-inv-cjk"}
    assert len(plan.inserts) == 1
    assert plan.inserts[0]["store_name"] == "APE 測試超商"


def test_hsbc_ocr_handles_subprocess_timeout_and_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from pathlib import Path
    from finance_ingest.parsers import hsbc_ocr

    monkeypatch.setattr(hsbc_ocr, "_ensure_compiled_ocr_binary", lambda: Path("/usr/bin/true"))

    def _raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="fake", timeout=1.0)

    monkeypatch.setattr(hsbc_ocr.subprocess, "run", _raise_timeout)
    assert hsbc_ocr.run_macos_vision_ocr_in_memory(b"%PDF", timeout=1.0) == []

    def _return_bad_json(*args, **kwargs):
        return subprocess.CompletedProcess(args=["fake"], returncode=0, stdout=b"not-json", stderr=b"")

    monkeypatch.setattr(hsbc_ocr.subprocess, "run", _return_bad_json)
    assert hsbc_ocr.run_macos_vision_ocr_in_memory(b"%PDF", timeout=1.0) == []
