from datetime import date
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import MagicMock, patch
from keyring.errors import KeyringLocked
from pypdf import PdfWriter
import pytest

from finance_ingest import health as _health_mod


@pytest.fixture(autouse=True)
def _isolate_lock_file(monkeypatch, tmp_path):
    """Prevent CLI unit tests from colliding with a live running finance-ingest lock."""
    monkeypatch.setattr(_health_mod, "LOCK_FILE", tmp_path / "test_ingest.lock")

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    compute_fingerprint,
    make_checksum,
    normalize_store_name,
    parse_roc_or_ad_date,
)
from finance_ingest.router import route_gmail_message
from finance_ingest.transfer_filter import filter_non_expenses
from finance_ingest.reconciler import (
    ExistingExpense,
    reconcile_source,
    sort_sources_for_processing,
)
from finance_ingest.classifier import classify_transactions
from finance_ingest.config import (
    AccountsConfig,
    ClassificationRule,
    OwnAccount,
    OwnerConfig,
    RecurringRule,
    RulesConfig,
)
from finance_ingest.keychain import (
    InvalidPdfPasswordError,
    KeychainLockedError,
    KeychainNotFoundError,
    extract_pdf_text_in_memory,
    get_secret,
)
from finance_ingest import cli
from finance_ingest import health
from finance_ingest.gws_client import GmailAttachment, GwsAuthError
from finance_ingest.supabase_repo import SupabaseRepo


def _sample_accounts() -> AccountsConfig:
    return AccountsConfig(
        owners={
            "Kigo": OwnerConfig(
                owner="Kigo",
                gws_config_dir="~/.config/gws-kigo",
                local_inbox_dir="~/Finance-Inbox/Kigo",
                keychain_keys={"id_upper": "kigo_id_upper"},
                own_accounts=[
                    OwnAccount(bank_code="807", last4="1111", label="永豐DAWHO"),
                    OwnAccount(bank_code="812", last4="2222", label="台新"),
                    OwnAccount(bank_code="052", last4="3333", label="渣打"),
                ],
                masked_names=["王○明", "王*明"],
            ),
            "PY": OwnerConfig(
                owner="PY",
                gws_config_dir="~/.config/gws-py",
                local_inbox_dir="~/Finance-Inbox/PY",
                keychain_keys={"id_upper": "py_id_upper"},
                own_accounts=[
                    OwnAccount(bank_code="822", last4="4444", label="中信房貸戶"),
                    OwnAccount(bank_code="822", prefix="99000", last4="12", label="中信遮罩測試"),
                ],
                masked_names=["林○華", "林*華"],
            ),
        }
    )


def _sample_rules() -> RulesConfig:
    return RulesConfig(
        store_aliases={
            "統一超商": "7-eleven",
            "全聯實業": "全聯",
            "全聯福利中心": "全聯",
        },
        multi_category_merchants=["蝦皮", "全聯", "7-eleven"],
        classification_rules=[
            ClassificationRule(
                pattern="幫寶適|卡多摩|尿布",
                match_items=True,
                category="育兒用品",
                paid_for="Both",
                goal_name=None,
            ),
            ClassificationRule(
                pattern="宜家|ikea",
                match_items=False,
                category="軟裝家具",
                paid_for="Both",
                goal_name="新家裝修",
            ),
            ClassificationRule(
                pattern="anthropic|spotify",
                match_items=False,
                category=None,
                paid_for="Kigo",
                goal_name=None,
            ),
        ],
        recurring_rules=[],
    )


class TestBaseHelpers:
    def test_normalize_store_name_nfkc_and_aliases(self):
        aliases = {"統一超商": "7-eleven", "全聯福利中心": "全聯"}
        assert normalize_store_name("　統一超商 台北門市 ", aliases) == "7-eleven 台北門市"
        assert normalize_store_name("ＡＢＣ　123", aliases) == "abc 123"

    def test_parse_roc_and_ad_dates(self):
        assert parse_roc_or_ad_date("115/12/06") == "2026-12-06"
        assert parse_roc_or_ad_date("1151124") == "2026-11-24"
        assert parse_roc_or_ad_date("2026/11/24") == "2026-11-24"
        assert parse_roc_or_ad_date("20261201") == "2026-12-01"
        with pytest.raises(ValueError):
            parse_roc_or_ad_date("invalid-date")

    def test_compute_fingerprint_distinguishes_seq_index_and_sign(self):
        fp0 = compute_fingerprint("sinopac_cc_stmt", "Kigo", "2026-11", "2026-11-10", Decimal("150"), "星巴克", 0)
        fp1 = compute_fingerprint("sinopac_cc_stmt", "Kigo", "2026-11", "2026-11-10", Decimal("150"), "星巴克", 1)
        fp_neg = compute_fingerprint("sinopac_cc_stmt", "Kigo", "2026-11", "2026-11-10", Decimal("-150"), "星巴克", 0)
        assert fp0 != fp1
        assert fp0 != fp_neg
        assert fp0.startswith("v1:sinopac_cc_stmt:Kigo:2026-11:2026-11-10:15000:")
        assert ":0" in fp0 and ":1" in fp1

    def test_checksum_tolerances_and_failure_detection(self):
        twd_ok = make_checksum("TWD", "TWD", Decimal("1000"), Decimal("1001"))
        twd_fail = make_checksum("TWD", "TWD", Decimal("1000"), Decimal("1002"))
        fx_ok = make_checksum("USD", "USD", Decimal("20.00"), Decimal("20.01"))
        fx_fail = make_checksum("USD", "USD", Decimal("20.00"), Decimal("20.02"))
        assert twd_ok.passed is True
        assert twd_fail.passed is False
        assert fx_ok.passed is True
        assert fx_fail.passed is False
        res = StatementResult("test", "Kigo", "2026-11", [], [twd_ok, fx_fail])
        assert res.checksum_ok is False


class TestRouter:
    def test_routes_phase1_banks_and_excludes_noise(self):
        assert route_gmail_message("CardAuthService@sinopac.com", "永豐銀行信用卡/簽帳金融卡 11月24日 網路消費通知", []) == "sinopac_cc_instant"
        assert route_gmail_message("SpendService@sinopac.com", "永豐銀行信用卡 12月10日 消費通知", ["daily.pdf"]) == "excluded_list"
        assert route_gmail_message("ebillservice@newebill.banksinopac.com.tw", "永豐銀行信用卡2026年11月份電子帳單通知", ["bill.pdf"]) == "sinopac_cc_stmt"
        assert route_gmail_message("ebillservice@newebill.banksinopac.com.tw", "王小明君 永豐銀行2026年11月份電子綜合對帳單", ["stmt.pdf"]) == "sinopac_bank_stmt"
        assert route_gmail_message("mma@sinopac.com", "DAWHO交易即時訊息通知--銀行交易", []) == "sinopac_dawho_tx"
        assert route_gmail_message("noreply@messaging.hsbc.com.tw", "匯豐(台灣)網路刷卡消費通知", []) == "hsbc_cc_instant"
        assert route_gmail_message("noreply@messaging.hsbc.com.tw", "匯豐(台灣)信用卡繳款入帳通知", []) == "excluded_list"
        assert route_gmail_message("HSBC@notification.hsbc.com.tw", "滙豐(台灣)商業銀行電子對帳單 Statement", ["09-12-2026.pdf"]) == "hsbc_stmt"
        assert route_gmail_message("webmaster@bhurecv.taishinbank.com.tw", "台新信用卡電子帳單 2026年11月", ["tsb.pdf"]) == "taishin_cc_stmt"
        assert route_gmail_message("scbebill@tw-standardchartered.com.tw", "渣打銀行115年11月綜合月結單", ["11511.PDF"]) == "sc_bank_stmt"
        assert route_gmail_message("SCBTW.TW@sc.com", "渣打銀行網路銀行【台幣存款轉帳】交易結果通知", []) == "sc_transfer_tx"
        assert route_gmail_message("SCBTW.TW@sc.com", "渣打銀行台幣轉帳預約通知", []) == "sc_transfer_tx"
        assert route_gmail_message("einvoice@einvoice.nat.gov.tw", "財政部電子發票整合服務平台[手機條碼]-消費發票彙整通知", ["inv.csv"]) == "mof_einvoice"
        assert route_gmail_message("rs@cf.taipeifubon.com.tw", "台北富邦銀行2026年12月信用卡帳單", []) == "notified_reminder"
        assert route_gmail_message("cht_ebpp@cht.com.tw", "中華電信115年11月電信費用通知單", ["cht.pdf"]) == "excluded_list"
        assert route_gmail_message("ebill@ebppsmtp.taipower.com.tw", "台電e-Bill115年11月電費通知", ["tp.pdf"]) == "excluded_list"
        assert route_gmail_message("noreply@uberegui.com", "電子發票開立通知", []) == "excluded_list"
        assert route_gmail_message("etrade@cathaysec.com.tw", "國泰綜合證券日對帳單", ["sec.pdf"]) == "excluded_list"


class TestTransferFilter:
    def test_filters_own_transfers_card_payments_and_securities_keeps_external(self):
        accounts = _sample_accounts()
        txs = [
            ParsedTransaction(
                date="2026-12-02", posting_date=None, store_name="轉帳給台新",
                amount=Decimal("40000"), currency="TWD", source_type="bank_tx",
                bank="永豐銀行", account_or_card_last4="1111", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account="812:00000000002222", counterparty_name="王○明",
                raw_flags={},
            ),
            # Pure account-number match (counterparty_name=None) exercises own_account_transfer branch
            ParsedTransaction(
                date="2026-12-03", posting_date=None, store_name="轉帳進中信房貸戶",
                amount=Decimal("35000"), currency="TWD", source_type="bank_stmt",
                bank="永豐銀行", account_or_card_last4="1111", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account="822000000004444", counterparty_name=None,
                raw_flags={},
            ),
            # Prefix+2-digit suffix masked SC scheduled transfer without holder name
            ParsedTransaction(
                date="2026-12-03", posting_date=None, store_name="預約轉帳房貸",
                amount=Decimal("50000"), currency="TWD", source_type="bank_tx",
                bank="渣打銀行", account_or_card_last4="3333", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account="822:99000*****12", counterparty_name=None,
                raw_flags={},
            ),
            ParsedTransaction(
                date="2026-12-05", posting_date=None, store_name="信用卡自動扣繳",
                amount=Decimal("18000"), currency="TWD", source_type="bank_stmt",
                bank="永豐銀行", account_or_card_last4="1111", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account=None, counterparty_name=None,
                raw_flags={"is_credit_card_payment": True},
            ),
            ParsedTransaction(
                date="2026-12-06", posting_date=None, store_name="國泰證券交割款",
                amount=Decimal("50000"), currency="TWD", source_type="bank_stmt",
                bank="永豐銀行", account_or_card_last4="1111", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account=None, counterparty_name=None,
                raw_flags={},
            ),
            ParsedTransaction(
                date="2026-12-07", posting_date=None, store_name="快樂托嬰中心學費",
                amount=Decimal("22000"), currency="TWD", source_type="bank_tx",
                bank="渣打銀行", account_or_card_last4="3333", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account="999988887777", counterparty_name="張○德",
                raw_flags={},
            ),
        ]
        kept, skipped = filter_non_expenses(txs, accounts)
        assert len(kept) == 1
        assert kept[0].store_name == "快樂托嬰中心學費"
        assert len(skipped) == 5
        assert any(reason.startswith("own_account_transfer:822-4444") for _, reason in skipped)
        assert any(reason == "own_account_transfer:822-99000...12" for _, reason in skipped)

        # HSBC /CCP/ credit card auto-debit on bank statement is also filtered
        ccp_tx = ParsedTransaction(
            date="2026-11-17", posting_date=None, store_name="/CCP/400000XXXXXX1234",
            amount=Decimal("20000"), currency="TWD", source_type="bank_stmt",
            bank="滙豐銀行", account_or_card_last4="1234",
        )
        kept_c, skipped_c = filter_non_expenses([ccp_tx], accounts)
        assert kept_c == []
        assert skipped_c[0][1] == "credit_card_payment"


class TestBidirectionalReconciler:
    def test_sort_sources_orders_date_asc_then_priority(self):
        items = [
            {"id": "inv", "source_date": "2026-12-02", "source_type": "mof_einvoice"},
            {"id": "stmt", "source_date": "2026-12-02", "source_type": "cc_stmt"},
            {"id": "inst", "source_date": "2026-12-02", "source_type": "cc_instant"},
            {"id": "earlier", "source_date": "2026-11-25", "source_type": "cc_stmt"},
        ]
        ordered = sort_sources_for_processing(items)
        assert [x["id"] for x in ordered] == ["earlier", "inst", "stmt", "inv"]

    def test_cc_stmt_reconciles_invoice_only_for_non_instant_cards(self):
        existing = [
            ExistingExpense(
                id="exp-inv-1",
                date="2026-11-12",
                store_name="全聯福利中心 市政店",
                amount=Decimal("1280"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id="AB12345678",
                reconciliation_status="invoice_only",
                metadata={"items": [{"name": "幫寶適尿布", "subtotal": 699}]},
            )
        ]
        stmt_tx = ParsedTransaction(
            date="2026-11-12", posting_date="2026-11-14", store_name="全聯實業",
            amount=Decimal("1280"), currency="TWD", source_type="cc_stmt",
            bank="台新銀行", account_or_card_last4="9012", einvoice_id=None,
            items=[], fx_original=None, raw_category_hint=None,
            counterparty_account=None, counterparty_name=None, raw_flags={},
        )
        plan = reconcile_source(
            parser_id="taishin_cc_stmt",
            owner="PY",
            period_or_ext="2026-11",
            transactions=[stmt_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-inv-1"
        assert plan.reconciles[0]["new_status"] == "reconciled"

    def test_einvoice_enriches_provisional_without_breaking_monthly_stmt_upgrade(self):
        existing = [
            ExistingExpense(
                id="exp-prov-1",
                date="2026-11-24",
                store_name="統一超商",
                amount=Decimal("168"),
                paid_by="Kigo",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "永豐銀行"},
            )
        ]
        inv_tx = ParsedTransaction(
            date="2026-11-24", posting_date=None, store_name="7-11 示範門市",
            amount=Decimal("168"), currency="TWD", source_type="mof_einvoice",
            bank=None, account_or_card_last4=None, einvoice_id="CD98765432",
            items=[{"name": "拿鐵咖啡", "subtotal": 168}], fx_original=None,
            raw_category_hint=None, counterparty_account=None, counterparty_name=None,
            raw_flags={},
        )
        plan = reconcile_source(
            parser_id="mof_einvoice",
            owner="Kigo",
            period_or_ext="2026-11",
            transactions=[inv_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["einvoice_id"] == "CD98765432"
        assert plan.reconciles[0]["new_status"] == "provisional"
        assert plan.reconciles[0]["metadata_patch"]["items"] == [{"name": "拿鐵咖啡", "subtotal": 168}]

    def test_fx_adjustment_on_already_reviewed_provisional_emits_delta_row_and_keeps_original_reviewed(self):
        existing = [
            ExistingExpense(
                id="exp-fx-1",
                date="2026-11-20",
                store_name="SPOTIFY",
                amount=Decimal("168"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "永豐銀行"},
            )
        ]
        stmt_tx = ParsedTransaction(
            date="2026-11-20", posting_date="2026-11-23", store_name="SPOTIFY TEST01",
            amount=Decimal("173"), currency="TWD", source_type="cc_stmt",
            bank="永豐銀行", account_or_card_last4="1234", einvoice_id=None,
            items=[], fx_original={"currency": "USD", "amount": 5.2},
            raw_category_hint=None, counterparty_account=None, counterparty_name=None,
            raw_flags={},
        )
        plan = reconcile_source(
            parser_id="sinopac_cc_stmt",
            owner="Kigo",
            period_or_ext="2026-11",
            transactions=[stmt_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["new_amount"] is None
        assert plan.reconciles[0]["new_status"] == "reconciled"
        assert len(plan.inserts) == 1
        assert plan.inserts[0]["amount"] == 5.0
        assert "匯差調整" in plan.inserts[0]["store_name"]

    def test_cross_owner_einvoice_flags_duplicate_instead_of_silent_merge(self):
        existing = [
            ExistingExpense(
                id="exp-kigo-1",
                date="2026-11-18",
                store_name="壽司郎示範店",
                amount=Decimal("1450"),
                paid_by="Kigo",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"bank": "永豐銀行"},
            )
        ]
        inv_tx = ParsedTransaction(
            date="2026-11-18", posting_date=None, store_name="壽司郎示範店",
            amount=Decimal("1450"), currency="TWD", source_type="mof_einvoice",
            bank=None, account_or_card_last4=None, einvoice_id="EF11112222",
            items=[{"name": "鮭魚握壽司", "subtotal": 1450}], fx_original=None,
            raw_category_hint=None, counterparty_account=None, counterparty_name=None,
            raw_flags={},
        )
        plan = reconcile_source(
            parser_id="mof_einvoice",
            owner="PY",
            period_or_ext="2026-11",
            transactions=[inv_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.reconciles) == 0
        assert len(plan.inserts) == 1
        assert plan.inserts[0]["is_duplicate"] is True
        assert plan.inserts[0]["metadata"]["duplicate_of_id"] == "exp-kigo-1"

    def test_partial_refund_never_overwrites_positive_expense(self):
        existing = [
            ExistingExpense(
                id="exp-pos-1",
                date="2026-11-10",
                store_name="AIRBNB",
                amount=Decimal("10000"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "滙豐銀行"},
            )
        ]
        refund_tx = ParsedTransaction(
            date="2026-11-11", posting_date="2026-11-12", store_name="AIRBNB",
            amount=Decimal("-10000"), currency="TWD", source_type="cc_stmt",
            bank="滙豐銀行", account_or_card_last4="8888", einvoice_id=None,
            items=[], fx_original=None, raw_category_hint=None,
            counterparty_account=None, counterparty_name=None, raw_flags={},
        )
        plan = reconcile_source(
            parser_id="hsbc_stmt",
            owner="PY",
            period_or_ext="2026-11",
            transactions=[refund_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.reconciles) == 0
        assert len(plan.inserts) == 1
        assert plan.inserts[0]["amount"] == -10000.0
        assert plan.inserts[0]["metadata"]["is_refund_or_credit"] is True

    def test_voided_einvoice_marks_existing_without_inserting(self):
        existing = [
            ExistingExpense(
                id="exp-void-1",
                date="2026-10-28",
                store_name="網路書店",
                amount=Decimal("520"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id="ZZ99998888",
                reconciliation_status="reconciled",
                metadata={},
            )
        ]
        void_tx = ParsedTransaction(
            date="2026-10-28", posting_date=None, store_name="網路書店",
            amount=Decimal("520"), currency="TWD", source_type="mof_einvoice",
            bank=None, account_or_card_last4=None, einvoice_id="ZZ99998888",
            items=[], fx_original=None, raw_category_hint=None,
            counterparty_account=None, counterparty_name=None,
            raw_flags={"is_voided": True},
        )
        plan = reconcile_source(
            parser_id="mof_einvoice",
            owner="Kigo",
            period_or_ext="2026-11",
            transactions=[void_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["metadata_patch"]["invoice_voided"] is True

    def test_taiwan_merchant_canonicalization_same_day_unique_and_sc_bank_stmt_reconcile(self):
        existing = [
            # Acquirer prefix + city/terminal suffix vs corporate legal suffix
            ExistingExpense(
                id="exp-tw-1", date="2026-11-10", store_name="連支＊測試快充",
                amount=Decimal("62"), paid_by="Kigo", is_reviewed=False,
                einvoice_id=None, reconciliation_status="statement_only", metadata={"bank": "永豐銀行"},
            ),
            # Brand name vs corporate legal name (same day, exact amount >= 50, unique 1-to-1)
            ExistingExpense(
                id="exp-tw-2", date="2026-11-12", store_name="測試商場G1201 TAICHU",
                amount=Decimal("699"), paid_by="Kigo", is_reviewed=False,
                einvoice_id=None, reconciliation_status="statement_only", metadata={"bank": "台新銀行"},
            ),
            # Tiny $20 item on same day with different name MUST NOT auto-merge
            ExistingExpense(
                id="exp-tw-3", date="2026-11-12", store_name="測試停車扣款",
                amount=Decimal("20"), paid_by="Kigo", is_reviewed=False,
                einvoice_id=None, reconciliation_status="provisional", metadata={"bank": "滙豐銀行"},
            ),
            # Foreign fee on same day MUST NOT auto-merge with domestic invoice
            ExistingExpense(
                id="exp-tw-4", date="2026-11-13", store_name="TESTSHOP 國外交易服務費",
                amount=Decimal("80"), paid_by="Kigo", is_reviewed=False,
                einvoice_id=None, reconciliation_status="statement_only", metadata={"bank": "台新銀行"},
            ),
            # Provisional SC transfer with rich memo for SC /Type3 PDF reconcile
            ExistingExpense(
                id="exp-sc-1", date="2026-11-25", store_name="測試學費轉帳",
                amount=Decimal("14000"), paid_by="Kigo", is_reviewed=False,
                einvoice_id=None, reconciliation_status="provisional", metadata={"bank": "渣打銀行"},
            ),
        ]
        inv_txs = [
            ParsedTransaction(
                date="2026-11-10", posting_date=None, store_name="測試快充股份有限公司",
                amount=Decimal("62"), currency="TWD", source_type="mof_einvoice",
                einvoice_id="AA11110001", items=[{"name": "充電費", "amount": 62}],
            ),
            ParsedTransaction(
                date="2026-11-12", posting_date=None, store_name="示範百貨實業股份有限公司",
                amount=Decimal("699"), currency="TWD", source_type="mof_einvoice",
                einvoice_id="AA11110002", items=[{"name": "日用品", "amount": 699}],
            ),
            ParsedTransaction(
                date="2026-11-12", posting_date=None, store_name="示範飲料有限公司",
                amount=Decimal("20"), currency="TWD", source_type="mof_einvoice",
                einvoice_id="AA11110003", items=[{"name": "紅茶", "amount": 20}],
            ),
            ParsedTransaction(
                date="2026-11-13", posting_date=None, store_name="示範超商有限公司",
                amount=Decimal("80"), currency="TWD", source_type="mof_einvoice",
                einvoice_id="AA11110004", items=[{"name": "便當", "amount": 80}],
            ),
        ]
        plan_inv = reconcile_source(
            parser_id="mof_einvoice", owner="Kigo", period_or_ext="2026-11",
            transactions=inv_txs, existing_expenses=existing, rules=_sample_rules(),
        )
        rec_targets = {r["target_expense_id"] for r in plan_inv.reconciles}
        assert rec_targets == {"exp-tw-1", "exp-tw-2"}
        assert len(plan_inv.inserts) == 2
        assert {i["einvoice_id"] for i in plan_inv.inserts} == {"AA11110003", "AA11110004"}

        # SC /Type3 bank_stmt ("渣打活存支出") reconciles cleanly onto provisional SC transfer
        sc_stmt_tx = ParsedTransaction(
            date="2026-11-25", posting_date=None, store_name="渣打活存支出",
            amount=Decimal("14000"), currency="TWD", source_type="bank_stmt",
            bank="渣打銀行", account_or_card_last4="3333",
        )
        plan_sc = reconcile_source(
            parser_id="sc_bank_stmt", owner="Kigo", period_or_ext="2026-11",
            transactions=[sc_stmt_tx], existing_expenses=existing, rules=_sample_rules(),
        )
        assert len(plan_sc.inserts) == 0
        assert len(plan_sc.reconciles) == 1
        assert plan_sc.reconciles[0]["target_expense_id"] == "exp-sc-1"
        assert plan_sc.reconciles[0]["new_status"] == "reconciled"

    def test_named_second_hsbc_alert_upgrades_generic_placeholder_in_place(self):
        existing = [
            ExistingExpense(
                id="exp-hsbc-1",
                date="2026-09-21",
                store_name="滙豐刷卡消費",
                amount=Decimal("12500"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant"},
            )
        ]
        second_alert = ParsedTransaction(
            date="2026-09-21",
            posting_date=None,
            store_name="示範醫院 Taipei City TW",
            amount=Decimal("12500"),
            currency="TWD",
            source_type="cc_instant",
            bank="滙豐銀行",
            account_or_card_last4="1111",
            einvoice_id=None,
            items=[],
            fx_original=None,
            raw_category_hint=None,
            counterparty_account=None,
            counterparty_name=None,
            raw_flags={},
        )
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-2",
            transactions=[second_alert],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-hsbc-1"
        assert plan.reconciles[0]["new_store_name"] == "示範醫院 Taipei City TW"

    def test_cc_stmt_upgrades_generic_linepay_but_rejects_trailing_dash_and_preserves_specific(self):
        existing = [
            ExistingExpense(
                id="exp-lp-1",
                date="2026-06-18",
                store_name="LINE Pay",
                amount=Decimal("3000"),
                paid_by="Kigo",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "永豐銀行"},
            ),
            ExistingExpense(
                id="exp-np-1",
                date="2026-07-23",
                store_name="藍新",
                amount=Decimal("4200"),
                paid_by="Kigo",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "永豐銀行"},
            ),
            ExistingExpense(
                id="exp-sb-1",
                date="2026-07-24",
                store_name="星巴克示範店",
                amount=Decimal("180"),
                paid_by="Kigo",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "永豐銀行"},
            ),
        ]
        stmt_txs = [
            ParsedTransaction(
                date="2026-06-18", posting_date="2026-06-23", store_name="連加＊ＬＩＮＥＰＡＹ＊示範餐館",
                amount=Decimal("3000"), currency="TWD", source_type="cc_stmt",
                bank="永豐銀行", account_or_card_last4="1234", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account=None, counterparty_name=None, raw_flags={},
            ),
            ParsedTransaction(
                date="2026-07-23", posting_date="2026-07-28", store_name="藍新－",
                amount=Decimal("4200"), currency="TWD", source_type="cc_stmt",
                bank="永豐銀行", account_or_card_last4="1234", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account=None, counterparty_name=None, raw_flags={},
            ),
            ParsedTransaction(
                date="2026-07-24", posting_date="2026-07-28", store_name="星巴克示範店TAIPEI",
                amount=Decimal("180"), currency="TWD", source_type="cc_stmt",
                bank="永豐銀行", account_or_card_last4="1234", einvoice_id=None,
                items=[], fx_original=None, raw_category_hint=None,
                counterparty_account=None, counterparty_name=None, raw_flags={},
            ),
        ]
        plan = reconcile_source(
            parser_id="sinopac_cc_stmt",
            owner="Kigo",
            period_or_ext="2026-08",
            transactions=stmt_txs,
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        rec_by_id = {r["target_expense_id"]: r for r in plan.reconciles}
        assert rec_by_id["exp-lp-1"]["new_store_name"] == "連加＊ＬＩＮＥＰＡＹ＊示範餐館"
        assert rec_by_id["exp-np-1"].get("new_store_name") is None
        assert rec_by_id["exp-sb-1"].get("new_store_name") is None

    def test_sc_bank_tx_upgrades_generic_sc_bank_stmt_placeholder_in_place(self):
        existing = [
            ExistingExpense(
                id="exp-sc-stmt-1",
                date="2026-10-30",
                store_name="渣打活存支出",
                amount=Decimal("18900"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"bank": "渣打銀行", "parser_id": "sc_bank_stmt"},
            )
        ]
        sc_tx = ParsedTransaction(
            date="2026-10-30",
            posting_date=None,
            store_name="示範充電樁",
            amount=Decimal("18900"),
            currency="TWD",
            source_type="bank_tx",
            bank="渣打銀行",
            account_or_card_last4="3333",
            einvoice_id=None,
            items=[],
            fx_original=None,
            raw_category_hint=None,
            counterparty_account=None,
            counterparty_name=None,
            raw_flags={},
        )
        plan = reconcile_source(
            parser_id="sc_transfer_tx",
            owner="PY",
            period_or_ext="msg-sc-1",
            transactions=[sc_tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-sc-stmt-1"
        assert plan.reconciles[0]["new_store_name"] == "示範充電樁"


class TestClassifier:
    def test_rules_match_items_and_goal_id_without_calling_llm(self):
        categories = [
            {"id": "cat-baby", "name": "育兒用品"},
            {"id": "cat-home", "name": "軟裝家具"},
        ]
        goals = [{"id": "goal-renovation", "name": "新家裝修"}]
        txs = [
            {
                "date": "2026-12-01",
                "store_name": "全聯福利中心",
                "amount": 699,
                "currency": "TWD",
                "paid_by": "Kigo",
                "metadata": {"items": [{"name": "幫寶適一級幫尿布", "subtotal": 699}]},
            },
            {
                "date": "2026-12-02",
                "store_name": "IKEA 示範店",
                "amount": 4500,
                "currency": "TWD",
                "paid_by": "PY",
                "metadata": {},
            },
            {
                "date": "2026-12-03",
                "store_name": "Anthropic",
                "amount": 650,
                "currency": "TWD",
                "paid_by": "Kigo",
                "metadata": {},
            },
        ]
        out = classify_transactions(
            txs,
            rules=_sample_rules(),
            categories=categories,
            goals=goals,
            recent_reviewed=[],
            use_llm=False,
        )
        assert out[0]["category_id"] == "cat-baby"
        assert out[0]["paid_for"] == "Both"
        assert out[0]["project_label"] == "general"
        assert out[0]["goal_id"] is None

        assert out[1]["category_id"] == "cat-home"
        assert out[1]["goal_id"] == "goal-renovation"
        assert out[1]["project_label"] == "goal"

        assert out[2]["category_id"] is None
        assert out[2]["paid_for"] == "Kigo"

    def test_llm_fallback_on_api_error_never_blocks_ingestion(self):
        txs = [{
            "date": "2026-12-05",
            "store_name": "未知新商家",
            "amount": 320,
            "currency": "TWD",
            "paid_by": "PY",
            "metadata": {},
        }]
        with patch("finance_ingest.classifier._call_gemini_batch", side_effect=RuntimeError("429 quota")):
            out = classify_transactions(
                txs,
                rules=_sample_rules(),
                categories=[{"id": "cat-1", "name": "餐飲外食"}],
                goals=[],
                recent_reviewed=[],
                use_llm=True,
                gemini_api_key="dummy-key",
            )
        assert out[0]["metadata"]["classification"]["method"] == "fallback_default"
        assert "429" in out[0]["metadata"]["classification"]["error"]


class TestKeychainAndCliGuards:
    def test_keychain_error_classification_and_encrypted_pdf_in_memory(self):
        with patch("finance_ingest.keychain.keyring.get_password", side_effect=KeyringLocked("locked")):
            with pytest.raises(KeychainLockedError):
                get_secret("kigo_id_upper")

        with patch("finance_ingest.keychain.keyring.get_password", return_value=None):
            with pytest.raises(KeychainNotFoundError):
                get_secret("nonexistent_key_xyz")

        # Real encrypted PDF in memory (zero disk files)
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("A123456789")
        buf = io.BytesIO()
        writer.write(buf)
        enc_bytes = buf.getvalue()

        with pytest.raises(InvalidPdfPasswordError):
            extract_pdf_text_in_memory(enc_bytes, password="WRONG")
        # Correct password succeeds without raising
        extracted = extract_pdf_text_in_memory(enc_bytes, password="A123456789")
        assert isinstance(extracted, str)

    def test_cli_allow_checksum_mismatch_requires_source_id(self):
        rc = cli.main(["run", "--schema", "dev", "--allow-checksum-mismatch"])
        assert rc == 2

    def test_cli_keychain_locked_exits_1_and_skips_health_in_dry_run(self):
        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), _sample_rules())),
            patch("finance_ingest.cli._make_repo", side_effect=KeychainLockedError("locked")),
            patch("finance_ingest.cli.write_health") as mock_health,
        ):
            rc = cli.main(["run", "--schema", "dev", "--dry-run"])
            assert rc == 1
            mock_health.assert_not_called()

    def test_cli_source_id_strictly_scopes_to_single_message(self):
        fake_repo = MagicMock()
        fake_repo.get_source_by_id.return_value = {"id": "src-1", "owner": "Kigo", "external_id": "msg-only-1"}
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_existing_expenses.return_value = []

        fake_client = MagicMock()
        fake_client.probe_profile.return_value = "test@example.com"
        fake_client.get_metadata.return_value = MagicMock(
            message_id="msg-only-1",
            sender="CardAuthService@sinopac.com",
            subject="永豐銀行信用卡/簽帳金融卡 11月24日 網路消費通知",
            internal_date_ms=1795400000000,
        )
        fake_client.get_full_message.return_value = (
            "末四碼 1234 於 2026-11-24 11:15 消費台幣168，商店名稱:TESTSHOP，實際",
            [],
        )

        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.GwsGmailClient", return_value=fake_client),
        ):
            rc = cli.main(["run", "--schema", "dev", "--dry-run", "--source-id", "src-1", "--allow-checksum-mismatch"])
            assert rc == 0
            fake_client.list_message_ids.assert_not_called()
            fake_client.get_metadata.assert_called_once_with("msg-only-1")
            fake_repo.ingest_source_batch.assert_not_called()

    def test_derive_bank_passwords_and_setup_keychain_auto_derivation(self):
        # Synthetic example matching HSBC's own cover-email example (1970-01-31, A123456789)
        pwds = cli.derive_bank_passwords("a123456789", "1970-01-31")
        assert pwds == {
            "id_upper": "A123456789",
            "taishin_cc": "890131",
            "dbs_cc": "67890131",
            "hsbc_stmt": "310170A12345",
        }
        with pytest.raises(ValueError):
            cli.derive_bank_passwords("INVALID", "19700131")
        with pytest.raises(ValueError):
            cli.derive_bank_passwords("A123456789", "19700230")

        saved: dict[str, str] = {}
        with (
            patch("finance_ingest.cli.load_dotenv"),
            patch("finance_ingest.cli.set_secret", side_effect=lambda k, v: saved.__setitem__(k, v)),
            patch("finance_ingest.cli.getpass.getpass", side_effect=["A123456789", "19700131"]),
        ):
            rc = cli.main(["setup-keychain", "--owner", "kigo"])
            assert rc == 0
            assert saved == {
                "kigo_id_upper": "A123456789",
                "kigo_taishin_cc": "890131",
                "kigo_dbs_cc": "67890131",
                "kigo_hsbc_stmt": "310170A12345",
            }


class TestRecurringReconcilerAndClassifier:
    def test_reconciler_recurring_case5_uses_recurring_fingerprint_and_skips_weak_dup(self):
        existing = [
            ExistingExpense(
                id="exp-existing-same-amt",
                date="2026-12-15",
                store_name="示範房貸扣款",
                amount=Decimal("45000"),
                paid_by="PY",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={},
            )
        ]
        tx = ParsedTransaction(
            date="2026-12-15",
            posting_date=None,
            store_name="中國信託房貸月付",
            amount=Decimal("45000"),
            currency="TWD",
            source_type="recurring",
            bank="中國信託銀行",
            raw_flags={
                "rule_id": "ctbc_mortgage",
                "paid_for": "Both",
                "category": "房貸利息",
                "goal_name": "新家裝修",
            },
        )
        plan = reconcile_source(
            parser_id="ctbc_mortgage",
            owner="PY",
            period_or_ext="2026-12",
            transactions=[tx],
            existing_expenses=existing,
            rules=_sample_rules(),
        )
        assert len(plan.reconciles) == 0
        assert len(plan.inserts) == 1
        ins = plan.inserts[0]
        assert ins["source_fingerprint"] == "v1:recurring:ctbc_mortgage:PY:2026-12"
        assert ins["reconciliation_status"] == "none"
        assert ins["paid_for"] == "Both"
        assert ins["is_duplicate"] is False
        assert ins["metadata"]["recurring_rule"] == {
            "rule_id": "ctbc_mortgage",
            "category": "房貸利息",
            "goal_name": "新家裝修",
        }

    def test_classifier_recurring_rule_short_circuit_skips_rules_and_llm(self):
        txs = [
            {
                "date": "2026-12-15",
                "store_name": "IKEA 示範房貸",  # Would match classification_rules if not short-circuited!
                "amount": 45000,
                "currency": "TWD",
                "paid_by": "PY",
                "paid_for": "PY",
                "metadata": {
                    "source_type": "recurring",
                    "recurring_rule": {
                        "rule_id": "ctbc_mortgage",
                        "category": "房貸本息",
                        "goal_name": "住宅目標",
                    },
                },
            },
            {
                "date": "2026-12-15",
                "store_name": "未對映房貸",
                "amount": 12000,
                "currency": "TWD",
                "paid_by": "PY",
                "paid_for": "Both",
                "metadata": {
                    "source_type": "recurring",
                    "recurring_rule": {
                        "rule_id": "other_rule",
                        "category": "不存在分類",
                        "goal_name": "不存在目標",
                    },
                },
            },
        ]
        with patch("finance_ingest.classifier._call_gemini_batch") as mock_llm:
            out = classify_transactions(
                txs,
                rules=_sample_rules(),
                categories=[{"id": "cat-mort", "name": "房貸本息"}, {"id": "cat-home", "name": "軟裝家具"}],
                goals=[{"id": "goal-house", "name": "住宅目標"}, {"id": "goal-renovation", "name": "新家裝修"}],
                recent_reviewed=[],
                use_llm=True,
                gemini_api_key="dummy-key",
            )
            mock_llm.assert_not_called()

        assert out[0]["category_id"] == "cat-mort"
        assert out[0]["goal_id"] == "goal-house"
        assert out[0]["project_label"] == "goal"
        assert out[0]["paid_for"] == "PY"
        assert out[0]["metadata"]["classification"] == {"method": "recurring_rule", "rule_id": "ctbc_mortgage"}

        assert out[1]["category_id"] is None
        assert out[1]["goal_id"] is None
        assert out[1]["project_label"] == "general"
        assert out[1]["paid_for"] == "Both"
        assert out[1]["metadata"]["classification"] == {"method": "recurring_rule", "rule_id": "other_rule"}


class TestSupabaseRepoPhase2Helpers:
    def test_supabase_repo_supports_both_legacy_jwt_and_sb_secret_keys(self):
        repo_jwt = SupabaseRepo("https://example.supabase.co", "eyJ_synthetic_jwt_placeholder", schema="dev")
        try:
            assert repo_jwt._headers["apikey"] == "eyJ_synthetic_jwt_placeholder"
            assert repo_jwt._headers["Authorization"] == "Bearer eyJ_synthetic_jwt_placeholder"
        finally:
            repo_jwt.close()

        repo_secret = SupabaseRepo("https://example.supabase.co", "sb_secret_synthetic_placeholder", schema="dev")
        try:
            assert repo_secret._headers["apikey"] == "sb_secret_synthetic_placeholder"
            assert "Authorization" not in repo_secret._headers
        finally:
            repo_secret.close()

    def test_get_processed_content_hashes_filters_only_processed_and_skipped_transfer(self):
        repo = SupabaseRepo(url="https://example.supabase.co", service_role_key="dummy", schema="dev")
        try:
            with patch.object(
                repo,
                "_get_all",
                return_value=[
                    {"channel": "local_folder", "external_id": "a.pdf", "content_hash": "hash_a", "status": "processed"},
                    {"channel": "local_folder", "external_id": "b.pdf", "content_hash": "hash_b", "status": "skipped_transfer"},
                    {"channel": "local_folder", "external_id": "c.pdf", "content_hash": "hash_c", "status": "needs_password"},
                    {"channel": "local_folder", "external_id": "d.pdf", "content_hash": "hash_d", "status": "checksum_mismatch"},
                    {"channel": "local_folder", "external_id": "e.pdf", "content_hash": "", "status": "processed"},
                    {"channel": "gmail", "external_id": "msg1", "content_hash": "hash_g", "status": "processed"},
                ],
            ):
                hashes = repo.get_processed_content_hashes("Kigo")
                assert hashes == {"hash_a": "a.pdf", "hash_b": "b.pdf"}
        finally:
            repo.close()

    def test_get_status_summary_sanitizes_pii_and_computes_counts_and_watermarks(self):
        repo = SupabaseRepo(url="https://example.supabase.co", service_role_key="dummy", schema="dev")
        try:
            sample_rows = [
                {
                    "id": "s1",
                    "channel": "gmail",
                    "owner": "Kigo",
                    "parser_id": "sinopac_cc_stmt",
                    "status": "processed",
                    "source_date": "2026-12-05T00:00:00+00:00",
                    "processed_at": "2026-12-06T00:00:00+00:00",
                    "subject_or_filename": "SENSITIVE_SUBJECT_SHOULD_NOT_LEAK",
                    "error_message": None,
                },
                {
                    "id": "s2",
                    "channel": "local_folder",
                    "owner": "PY",
                    "parser_id": "fubon_cc_local",
                    "status": "needs_password",
                    "source_date": "2026-12-08T00:00:00+00:00",
                    "processed_at": "2026-12-09T00:00:00+00:00",
                    "subject_or_filename": "SENSITIVE_FILE.pdf",
                    "error_message": "SENSITIVE_PWD_HINT",
                },
            ]
            with patch.object(repo, "_get_all", return_value=sample_rows):
                summary = repo.get_status_summary(days=30)
            assert summary["counts_by_status"]["processed"] == 1
            assert summary["counts_by_status"]["needs_password"] == 1
            assert summary["watermarks"]["gmail:Kigo"] == "2026-12-05T00:00:00+00:00"
            assert len(summary["anomalies"]) == 1
            anom = summary["anomalies"][0]
            assert anom["id"] == "s2"
            assert anom["status"] == "needs_password"
            assert "subject_or_filename" not in anom
            assert "error_message" not in anom
            assert "SENSITIVE" not in json.dumps(summary)
        finally:
            repo.close()


class TestHealthPhase2:
    def test_read_health_and_full_schema_for_all_statuses(self, tmp_path: Path):
        hp = tmp_path / "health.json"
        assert health.read_health(hp) is None

        for status_val in ("ok", "partial_failure", "auth_error", "skipped_locked", "fatal"):
            health.write_health({"status": status_val}, health_path=hp)
            data = health.read_health(hp)
            assert data is not None
            assert data["status"] == status_val
            assert "last_run_at" in data
            assert data["gws_auth_ok"] == {"kigo": False, "py": False}
            assert data["keychain_locked"] is False
            assert data["sources_processed"] == 0
            assert data["expenses_inserted"] == 0
            assert data["expenses_reconciled"] == 0
            assert data["failures"] == []


class TestCliPhase2ChannelsAndOps:
    def test_gmail_query_includes_phase2_keywords_and_excludes_payment_slip_pdf(self):
        for kw in ("交易明細", "代扣繳", "火險", "地震險", "房貸", "利率"):
            assert kw in cli.GMAIL_CANDIDATE_QUERY_TEMPLATE

        assert cli.PARSER_PASSWORD_ROLE["dbs_cc_stmt"] == "dbs_cc"
        assert cli.PARSER_PASSWORD_ROLE["cathay_cc_stmt"] == "id_upper"
        assert cli.PARSER_PASSWORD_ROLE["sc_cc_stmt"] == "id_upper"
        assert cli.PARSER_PASSWORD_ROLE["taishin_bank_stmt"] == "id_upper"
        assert cli.PARSER_PASSWORD_ROLE["landbank_bank_stmt"] == "id_upper"
        assert cli.PARSER_SOURCE_TYPE["ctbc_mortgage"] == "recurring"
        assert cli.PARSER_SOURCE_TYPE["sinopac_autodebit"] == "bank_tx"

        fake_repo = MagicMock()
        fake_repo.get_source_by_id.return_value = {
            "id": "src-pdf-1",
            "channel": "gmail",
            "owner": "Kigo",
            "external_id": "msg-cathay-1",
        }
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_existing_expenses.return_value = []

        fake_client = MagicMock()
        fake_client.probe_profile.return_value = "test@example.com"
        fake_client.get_metadata.return_value = MagicMock(
            message_id="msg-cathay-1",
            sender="service@pxbillrc01.cathaybk.com.tw",
            subject="國泰世華銀行信用卡2026年11月電子帳單",
            internal_date_ms=1795400000000,
        )
        fake_client.get_full_message.return_value = (
            "",
            [
                GmailAttachment(filename="信用卡繳款聯.pdf", mime_type="application/pdf", attachment_id="att-slip"),
                GmailAttachment(filename="信用卡電子帳單消費明細.pdf", mime_type="application/pdf", attachment_id="att-stmt"),
            ],
        )
        fake_client.download_attachment.return_value = b"%PDF-1.4"

        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.GwsGmailClient", return_value=fake_client),
            patch("finance_ingest.cli.get_secret", return_value="A123456789"),
            patch("finance_ingest.cli.extract_pdf_text_in_memory", return_value="2026年11月\n本期新增消費 100\n2026/11/01 2026/11/02 TESTSTORE 100\n"),
        ):
            rc = cli.main(["run", "--schema", "dev", "--dry-run", "--source-id", "src-pdf-1"])
            assert rc == 0
            fake_client.download_attachment.assert_called_once_with("msg-cathay-1", "att-stmt")

    def test_local_inbox_apfs_scan_sha256_dedup_unknown_pdf_no_llm_and_notification(self, tmp_path: Path):
        inbox_kigo = tmp_path / "Kigo"
        inbox_kigo.mkdir(parents=True)
        # Valid Fubon PDF (uppercase .PDF tests APFS case-insensitive scan)
        valid_pdf = inbox_kigo / "fubon_202611.PDF"
        valid_pdf.write_bytes(b"VALID_FUBON_BYTES")
        dup_pdf = inbox_kigo / "fubon_copy.pdf"
        dup_pdf.write_bytes(b"VALID_FUBON_BYTES")
        unknown_pdf = inbox_kigo / "random_scan.pdf"
        unknown_pdf.write_bytes(b"UNKNOWN_PDF_BYTES")

        valid_hash = hashlib.sha256(b"VALID_FUBON_BYTES").hexdigest()

        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="~/.config/gws-kigo",
                    local_inbox_dir=str(inbox_kigo),
                    keychain_keys={"id_upper": "kigo_id_upper"},
                )
            }
        )
        fake_repo = MagicMock()
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_processed_content_hashes.return_value = {}
        fake_repo.get_existing_expenses.return_value = []
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-loc-1", "inserted": 1, "reconciled": 0}

        def fake_extract(raw_bytes: bytes, password: str | None = None) -> str:
            if raw_bytes == b"VALID_FUBON_BYTES":
                return "台北富邦銀行 2026年11月 信用卡對帳單\n本期新增消費 500\n2026/11/05 2026/11/06 示範商店 500\n"
            return "Some unrelated document without bank headers"

        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.get_secret", return_value="A123456789"),
            patch("finance_ingest.cli.extract_pdf_text_in_memory", side_effect=fake_extract),
            patch("finance_ingest.cli.classify_transactions", side_effect=lambda txs, **kw: txs) as mock_cls,
            patch("finance_ingest.cli.write_health") as mock_health,
            patch("finance_ingest.cli.notify_macos") as mock_notify,
        ):
            rc = cli.main(["run", "--schema", "dev", "--owner", "kigo", "--channel", "local_folder"])
            assert rc == 1  # partial_failure because random_scan.pdf failed unknown-format check

        # Verify: fubon_202611.PDF processed, fubon_copy.pdf skipped_duplicate, random_scan.pdf failed without LLM
        batch_calls = fake_repo.ingest_source_batch.call_args_list
        statuses = {c.args[0]["external_id"]: c.args[0]["status"] for c in batch_calls}
        assert statuses["fubon_202611.PDF"] == "processed"
        assert statuses["fubon_copy.pdf"] == "skipped_duplicate"
        assert statuses["random_scan.pdf"] == "failed"
        assert "Unknown local PDF format" in next(
            c.args[0]["error_message"] for c in batch_calls if c.args[0]["external_id"] == "random_scan.pdf"
        )
        # Gemini/classifier must only be called once (for valid Fubon tx), never for unknown PDF
        assert mock_cls.call_count == 1
        # macOS notification fired for fubon_cc_local insert
        assert any("入帳完成" in str(c.args[0]) for c in mock_notify.call_args_list)
        assert mock_health.call_args.args[0]["status"] == "partial_failure"
        assert valid_hash in [c.args[0].get("content_hash") for c in batch_calls]

    def test_recurring_channel_and_source_id_dispatch(self):
        rules = RulesConfig(
            recurring_rules=[
                RecurringRule(
                    id="ctbc_mortgage",
                    enabled=True,
                    owner="PY",
                    paid_for="Both",
                    day_of_month=15,
                    store_name="中國信託房貸月付",
                    amount=45000,
                    category="房貸本息",
                    goal_name=None,
                    start_month="2026-10",
                )
            ]
        )
        accounts = _sample_accounts()
        fake_repo = MagicMock()
        fake_repo.get_categories.return_value = [{"id": "cat-mort", "name": "房貸本息"}]
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {
            ("recurring", "ctbc_mortgage:2026-10", 0): "processed",
            ("recurring", "ctbc_mortgage:2026-11", 0): "skipped_duplicate",
        }
        fake_repo.get_existing_expenses.return_value = []
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-rec-1", "inserted": 1, "reconciled": 0}

        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, rules)),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.write_health") as mock_health,
            patch("finance_ingest.cli._today", return_value=date(2026, 12, 20)),
        ):
            rc = cli.main(["run", "--schema", "dev", "--owner", "py", "--channel", "recurring"])
            assert rc == 0

        assert fake_repo.ingest_source_batch.call_count == 1
        src_arg, inserts_arg, _ = fake_repo.ingest_source_batch.call_args.args
        assert src_arg["channel"] == "recurring"
        assert src_arg["parser_id"] == "ctbc_mortgage"
        assert src_arg["external_id"] == "ctbc_mortgage:2026-12"
        assert inserts_arg[0]["source_fingerprint"] == "v1:recurring:ctbc_mortgage:PY:2026-12"
        assert inserts_arg[0]["category_id"] == "cat-mort"
        assert mock_health.call_args.args[0]["status"] == "ok"

        # Now test --source-id dispatch for recurring past month (even if today is early in another month)
        fake_repo.reset_mock()
        fake_repo.get_source_by_id.return_value = {
            "id": "src-rec-past",
            "channel": "recurring",
            "owner": "PY",
            "external_id": "ctbc_mortgage:2026-10",
        }
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-rec-past", "inserted": 1, "reconciled": 0}
        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, rules)),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.write_health"),
            patch("finance_ingest.cli._today", return_value=date(2026, 10, 1)),
        ):
            rc = cli.main(["run", "--schema", "dev", "--source-id", "src-rec-past"])
            assert rc == 0
        assert fake_repo.ingest_source_batch.call_count == 1
        assert fake_repo.ingest_source_batch.call_args.args[0]["external_id"] == "ctbc_mortgage:2026-10"

    def test_auth_error_health_status_and_status_command_json(self, tmp_path: Path, capsys):
        fake_repo = MagicMock()
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_client = MagicMock()
        fake_client.probe_profile.side_effect = GwsAuthError("expired")

        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.GwsGmailClient", return_value=fake_client),
            patch("finance_ingest.cli.write_health") as mock_health,
            patch("finance_ingest.cli.notify_macos"),
        ):
            rc = cli.main(["run", "--schema", "dev", "--channel", "gmail"])
            assert rc == 1
            assert mock_health.call_args.args[0]["status"] == "auth_error"

        # Status --json output
        inbox_kigo = tmp_path / "Kigo"
        inbox_kigo.mkdir()
        (inbox_kigo / "pending.pdf").write_bytes(b"PDF")
        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="~/.config/gws-kigo",
                    local_inbox_dir=str(inbox_kigo),
                )
            }
        )
        fake_repo.get_status_summary.return_value = {
            "days": 30,
            "total_sources": 2,
            "counts_by_status": {"processed": 2},
            "watermarks": {"gmail:Kigo": "2026-12-10T00:00:00+00:00"},
            "anomalies": [],
        }
        fake_repo.get_processed_source_keys.return_value = {}
        hp = tmp_path / "health.json"
        health.write_health({"status": "ok"}, health_path=hp)
        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.read_health", return_value=health.read_health(hp)),
        ):
            rc = cli.main(["status", "--schema", "dev", "--json"])
            assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["health"]["status"] == "ok"
        assert payload["counts_by_status"]["processed"] == 2
        assert payload["local_inbox_pending"]["Kigo"] == 1

    def test_local_folder_source_id_replay_bypasses_self_hash_and_keychain_locked(self, tmp_path: Path):
        inbox_kigo = tmp_path / "Kigo"
        inbox_kigo.mkdir()
        pdf_path = inbox_kigo / "fubon_202611.pdf"
        pdf_bytes = b"FUBON_REPLAY_BYTES"
        pdf_path.write_bytes(pdf_bytes)
        pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()

        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="~/.config/gws-kigo",
                    local_inbox_dir=str(inbox_kigo),
                    keychain_keys={"id_upper": "kigo_id_upper"},
                )
            }
        )
        fake_repo = MagicMock()
        fake_repo.get_source_by_id.return_value = {
            "id": "src-loc-replay",
            "channel": "local_folder",
            "owner": "Kigo",
            "external_id": "fubon_202611.pdf",
        }
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {("local_folder", "fubon_202611.pdf", 0): "processed"}
        fake_repo.get_processed_content_hashes.return_value = {pdf_hash: "fubon_202611.pdf"}
        fake_repo.get_existing_expenses.return_value = []
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-loc-replay", "inserted": 1, "reconciled": 0}

        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.get_secret", return_value="A123456789"),
            patch(
                "finance_ingest.cli.extract_pdf_text_in_memory",
                return_value="台北富邦銀行 2026年11月 信用卡對帳單\n本期新增消費 200\n2026/11/05 2026/11/06 示範商店 200\n",
            ),
            patch("finance_ingest.cli.write_health"),
            patch("finance_ingest.cli.notify_macos"),
        ):
            rc = cli.main(["run", "--schema", "dev", "--source-id", "src-loc-replay"])
            assert rc == 0
        assert fake_repo.ingest_source_batch.call_args.args[0]["status"] == "processed"

        # KeychainLockedError in local_folder does not write needs_password and exits 1
        fake_repo.reset_mock()
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_processed_content_hashes.return_value = {}
        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.get_secret", side_effect=KeychainLockedError("locked")),
            patch("finance_ingest.cli.write_health") as mock_health,
        ):
            rc = cli.main(["run", "--schema", "dev", "--owner", "kigo", "--channel", "local_folder"])
            assert rc == 1
            fake_repo.ingest_source_batch.assert_not_called()
            assert mock_health.call_args.args[0]["keychain_locked"] is True
            assert mock_health.call_args.args[0]["status"] == "partial_failure"

    def test_fatal_error_writes_fatal_health_and_exits_2(self):
        fake_repo = MagicMock()
        fake_repo.get_categories.side_effect = RuntimeError("db connection lost")
        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.write_health") as mock_health,
        ):
            rc = cli.main(["run", "--schema", "dev"])
            assert rc == 2
            assert mock_health.call_args.args[0]["status"] == "fatal"

    def test_notified_reminder_maps_semantic_parser_id_for_fubon_cathay_ctbc(self):
        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="~/.config/gws-kigo",
                    local_inbox_dir="",
                )
            }
        )
        fake_repo = MagicMock()
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_existing_expenses.return_value = []
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-rem", "inserted": 0, "reconciled": 0}

        fake_client = MagicMock()
        fake_client.probe_profile.return_value = "test@example.com"
        fake_client.list_message_ids.return_value = ["m-fubon", "m-cathay", "m-ctbc"]
        fake_client.get_metadata.side_effect = [
            MagicMock(
                message_id="m-fubon",
                sender="rs@cf.taipeifubon.com.tw",
                subject="台北富邦銀行2026年12月信用卡帳單",
                internal_date_ms=1795400000000,
            ),
            MagicMock(
                message_id="m-cathay",
                sender="service@pxbillrc01.cathaybk.com.tw",
                subject="國泰世華銀行2026年12月綜合對帳單",
                internal_date_ms=1795400100000,
            ),
            MagicMock(
                message_id="m-ctbc",
                sender="bank.csc@inib.ctbcbank.com",
                subject="房貸利率調整通知",
                internal_date_ms=1795400200000,
            ),
        ]

        with (
            patch("finance_ingest.cli._load_configs", return_value=(accounts, _sample_rules())),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.GwsGmailClient", return_value=fake_client),
            patch("finance_ingest.cli.write_health"),
            patch("finance_ingest.cli.notify_macos"),
        ):
            rc = cli.main(["run", "--schema", "dev", "--owner", "kigo", "--channel", "gmail"])
            assert rc == 0

        persisted = {c.args[0]["external_id"]: c.args[0] for c in fake_repo.ingest_source_batch.call_args_list}
        assert persisted["m-fubon"]["status"] == "notified_reminder"
        assert persisted["m-fubon"]["parser_id"] == "fubon_cc_local"
        assert persisted["m-cathay"]["status"] == "notified_reminder"
        assert persisted["m-cathay"]["parser_id"] == "cathay_bank_stmt"
        assert persisted["m-ctbc"]["status"] == "notified_reminder"
        assert persisted["m-ctbc"]["parser_id"] == "ctbc_mortgage"

    def test_recurring_source_id_malformed_ym_isolates_as_partial_failure_not_fatal(self):
        rules = RulesConfig(
            recurring_rules=[
                RecurringRule(
                    id="ctbc_mortgage",
                    enabled=True,
                    owner="PY",
                    paid_for="Both",
                    day_of_month=15,
                    store_name="中國信託房貸月付",
                    amount=45000,
                    category=None,
                    goal_name=None,
                    start_month="2026-10",
                )
            ]
        )
        fake_repo = MagicMock()
        fake_repo.get_source_by_id.return_value = {
            "id": "src-bad-ym",
            "channel": "recurring",
            "owner": "PY",
            "external_id": "ctbc_mortgage:BAD_YM",
        }
        fake_repo.get_categories.return_value = []
        fake_repo.get_goals.return_value = []
        fake_repo.get_recent_reviewed_expenses.return_value = []
        fake_repo.get_processed_source_keys.return_value = {}
        fake_repo.get_existing_expenses.return_value = []

        with (
            patch("finance_ingest.cli._load_configs", return_value=(_sample_accounts(), rules)),
            patch("finance_ingest.cli._make_repo", return_value=fake_repo),
            patch("finance_ingest.cli.write_health") as mock_health,
        ):
            rc = cli.main(["run", "--schema", "dev", "--source-id", "src-bad-ym"])
            assert rc == 1
            assert mock_health.call_args.args[0]["status"] == "partial_failure"
            assert len(mock_health.call_args.args[0]["failures"]) == 1
            assert fake_repo.ingest_source_batch.call_args.args[0]["status"] == "failed"

    def test_sc_skipped_transfer_refs_suppresses_sc_bank_stmt_own_transfer(self):
        fake_repo = MagicMock()
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-sc", "inserted": 0, "reconciled": 0}
        fake_repo.get_existing_expenses.return_value = []
        accounts = _sample_accounts()
        owner_cfg = accounts.owners["Kigo"]
        skipped_refs: dict[tuple[str, str, int], int] = {}
        health = {"sources_processed": 0, "expenses_inserted": 0, "expenses_reconciled": 0, "failures": []}

        # 1. sc_transfer_tx detects own-account transfer and records skipped_transfer_ref
        xfer_res = StatementResult(
            parser_id="sc_transfer_tx",
            owner="Kigo",
            statement_period="2026-11",
            transactions=[
                ParsedTransaction(
                    date="2026-11-15", posting_date=None, store_name="轉台新",
                    amount=Decimal("20000"), currency="TWD", source_type="bank_tx",
                    bank="渣打銀行", account_or_card_last4="3333",
                    counterparty_account="812:00000000002222", counterparty_name="王○明",
                )
            ],
        )
        st1, _, _, _ = cli._ingest_parsed_result(
            parsed=xfer_res,
            src_base={"channel": "gmail", "owner": "Kigo", "external_id": "m1", "attachment_index": 0, "parser_id": "sc_transfer_tx"},
            period_or_ext="2026-11", label="sc xfer", owner_cfg=owner_cfg, accounts=accounts,
            rules=_sample_rules(), repo=fake_repo, existing=[], categories=[], goals=[], recent_reviewed=[],
            use_llm=False, gemini_key=None, dry_run=False, allow_checksum_mismatch=False, health=health,
            skipped_transfer_refs=skipped_refs,
        )
        assert st1 == "skipped_transfer"
        assert skipped_refs[("渣打銀行", "2026-11-15", 2000000)] == 1

        # 2. sc_bank_stmt with generic "渣打活存支出" for the same date+amount is suppressed
        stmt_res = StatementResult(
            parser_id="sc_bank_stmt",
            owner="Kigo",
            statement_period="2026-11",
            transactions=[
                ParsedTransaction(
                    date="2026-11-15", posting_date=None, store_name="渣打活存支出",
                    amount=Decimal("20000"), currency="TWD", source_type="bank_stmt",
                    bank="渣打銀行", account_or_card_last4="3333",
                )
            ],
            checksums=[make_checksum("渣打台幣活存餘額", "TWD", Decimal("0"), Decimal("0"))],
        )
        st2, _, _, _ = cli._ingest_parsed_result(
            parsed=stmt_res,
            src_base={"channel": "gmail", "owner": "Kigo", "external_id": "m2", "attachment_index": 0, "parser_id": "sc_bank_stmt"},
            period_or_ext="2026-11", label="sc stmt", owner_cfg=owner_cfg, accounts=accounts,
            rules=_sample_rules(), repo=fake_repo, existing=[], categories=[], goals=[], recent_reviewed=[],
            use_llm=False, gemini_key=None, dry_run=False, allow_checksum_mismatch=False, health=health,
            skipped_transfer_refs=skipped_refs,
        )
        assert st2 == "skipped_transfer"
        assert skipped_refs[("渣打銀行", "2026-11-15", 2000000)] == 0



