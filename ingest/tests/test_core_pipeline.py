from decimal import Decimal
import io
from unittest.mock import MagicMock, patch
from keyring.errors import KeyringLocked
from pypdf import PdfWriter
import pytest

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
from finance_ingest.config import AccountsConfig, OwnerConfig, OwnAccount, RulesConfig, ClassificationRule
from finance_ingest.keychain import (
    InvalidPdfPasswordError,
    KeychainLockedError,
    KeychainNotFoundError,
    extract_pdf_text_in_memory,
    get_secret,
)
from finance_ingest import cli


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
