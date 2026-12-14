"""TDD regression tests (100% synthetic anonymized fixtures) for the 6 systemic ingestion pipeline bugs."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from finance_ingest import cli
from finance_ingest.config import AccountsConfig, OwnAccount, OwnerConfig, RulesConfig, load_accounts_config
from finance_ingest.parsers.base import ParsedTransaction, StatementResult, make_checksum
from finance_ingest.parsers.hsbc import parse_hsbc_cc_instant_html
from finance_ingest.parsers.sc import parse_sc_transfer_tx_html
from finance_ingest.parsers.taishin import parse_taishin_bank_stmt_text
from finance_ingest.reconciler import ExistingExpense, reconcile_source
from finance_ingest.transfer_filter import filter_non_expenses


def _rules() -> RulesConfig:
    return RulesConfig(
        store_aliases={"優食台灣": "uber eats", "ubereats": "uber eats"},
        multi_category_merchants=[],
        classification_rules=[],
        recurring_rules=[],
    )


class TestBug1WeakDuplicateGuards:
    def test_weak_dup_does_not_flag_monthly_installments_across_statement_periods(self):
        existing = [
            ExistingExpense(
                id="exp-tax-01",
                date="2026-06-15",
                store_name="示範年度稅款 第01/12期",
                amount=Decimal("50000"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={
                    "source_type": "cc_stmt",
                    "bank": "台新銀行",
                    "statement_period": "2026-06",
                    "installment": "01/12",
                },
            ),
            ExistingExpense(
                id="exp-dept-01",
                date="2026-07-19",
                store_name="6- 1 期 : 示範百貨公司",
                amount=Decimal("1000"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={
                    "source_type": "cc_stmt",
                    "bank": "永豐銀行",
                    "statement_period": "2026-08",
                    "installment": "1/6",
                },
            ),
        ]
        incoming = [
            ParsedTransaction(
                date="2026-06-15",
                posting_date="2026-07-15",
                store_name="示範年度稅款 第02/12期",
                amount=Decimal("50000"),
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
                raw_flags={"is_installment": "02/12"},
            ),
            ParsedTransaction(
                date="2026-07-19",
                posting_date="2026-09-21",
                store_name="6- 2 期 : 示範百貨公司",
                amount=Decimal("1000"),
                currency="TWD",
                source_type="cc_stmt",
                bank="永豐銀行",
                raw_flags={"is_installment": "2/6"},
            ),
        ]
        plan = reconcile_source(
            parser_id="taishin_cc_stmt",
            owner="Kigo",
            period_or_ext="2026-07",
            transactions=incoming,
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 2
        assert all(ins["is_duplicate"] is False for ins in plan.inserts)

    def test_weak_dup_does_not_flag_unrelated_merchants_fx_fees_or_adjacent_day_cc_stmt(self):
        existing = [
            # Unrelated dessert shop 196 vs braised snack shop 195
            ExistingExpense(
                id="exp-dessert",
                date="2026-04-19",
                store_name="明月甜品商行",
                amount=Decimal("196"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id="AB11112222",
                reconciliation_status="invoice_only",
                metadata={"source_type": "mof_einvoice"},
            ),
            # Food order 218 vs FX service fee 218
            ExistingExpense(
                id="exp-food",
                date="2026-04-06",
                store_name="優步福爾摩沙－示範章魚燒",
                amount=Decimal("218"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"source_type": "cc_stmt", "bank": "永豐銀行", "statement_period": "2026-04"},
            ),
            # Daily parking 20 on 11-05 vs 11-06
            ExistingExpense(
                id="exp-park-1",
                date="2026-11-05",
                store_name="DEMO*PARKINGCOLTD",
                amount=Decimal("20"),
                paid_by="PY",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"source_type": "cc_stmt", "bank": "台新銀行", "statement_period": "2026-11"},
            ),
            # Two distinct charities on same day
            ExistingExpense(
                id="exp-charity-1",
                date="2026-10-15",
                store_name="星海社會福利慈善基金會",
                amount=Decimal("1000"),
                paid_by="Kigo",
                is_reviewed=True,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"source_type": "cc_stmt", "bank": "台新銀行", "statement_period": "2026-10"},
            ),
        ]
        tx_kigo = [
            ParsedTransaction(
                date="2026-04-19",
                posting_date="2026-04-21",
                store_name="全支付－紅屋滷味TAIPEI",
                amount=Decimal("195"),
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
            ),
            ParsedTransaction(
                date="2026-04-08",
                posting_date="2026-04-13",
                store_name="國外交易服務費－14525.00",
                amount=Decimal("218"),
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
            ),
            ParsedTransaction(
                date="2026-10-15",
                posting_date="2026-10-17",
                store_name="藍山醫療公益協會",
                amount=Decimal("1000"),
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
            ),
        ]
        plan_kigo = reconcile_source(
            parser_id="taishin_cc_stmt",
            owner="Kigo",
            period_or_ext="2026-05",
            transactions=tx_kigo,
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan_kigo.inserts) == 3
        assert all(ins["is_duplicate"] is False for ins in plan_kigo.inserts)

        tx_py = [
            ParsedTransaction(
                date="2026-11-06",
                posting_date="2026-11-08",
                store_name="DEMO*PARKINGCOLTD",
                amount=Decimal("20"),
                currency="TWD",
                source_type="cc_stmt",
                bank="台新銀行",
            )
        ]
        plan_py = reconcile_source(
            parser_id="taishin_cc_stmt",
            owner="PY",
            period_or_ext="2026-11",
            transactions=tx_py,
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan_py.inserts) == 1
        assert plan_py.inserts[0]["is_duplicate"] is False


class TestBug2ScTransferStatusFilter:
    def test_sc_transfer_tx_rejects_failed_and_schedule_setup_emails_keeps_succeeded(self):
        failed_html = """
        <html><body>
        <p>以下明細為您於網路銀行進行交易之成交回報資料：交易失敗 (轉出帳號帳戶餘額不足)</p>
        <table>
          <tr><td>交易時間：</td><td>週期性預約交易 2026/07/10 10:35:21</td></tr>
          <tr><td>台幣轉出帳號：</td><td>00000*****1111</td></tr>
          <tr><td>轉入銀行：</td><td>822</td></tr>
          <tr><td>台幣轉入帳號：</td><td>99000*****12</td></tr>
          <tr><td>轉帳金額：</td><td>35,000</td></tr>
          <tr><td>附言欄：</td><td>共用房貸</td></tr>
        </table>
        <p>Your transaction has NOT been made. (The debit account has insufficient balance.)</p>
        </body></html>
        """
        assert parse_sc_transfer_tx_html(failed_html, owner="Kigo").transactions == []

        setup_only_html = """
        <html><body>
        <p>以下明細為您於網路銀行進行預約轉帳設定：預約成功</p>
        <table>
          <tr><td>交易時間：</td><td>週期性預約交易 2026/04/10 09:00:00</td></tr>
          <tr><td>台幣轉出帳號：</td><td>00000*****1111</td></tr>
          <tr><td>轉入銀行：</td><td>822</td></tr>
          <tr><td>台幣轉入帳號：</td><td>99000*****12</td></tr>
          <tr><td>轉帳金額：</td><td>35,000</td></tr>
          <tr><td>附言欄：</td><td>共用房貸</td></tr>
        </table>
        </body></html>
        """
        assert parse_sc_transfer_tx_html(setup_only_html, owner="Kigo").transactions == []

        succeeded_html = """
        <html><body>
        <p>以下明細為您於網路銀行進行交易之成交回報資料：交易成功</p>
        <table>
          <tr><td>交易時間：</td><td>週期性預約交易 2026/10/10 08:54:07</td></tr>
          <tr><td>台幣轉出帳號：</td><td>00000*****1111</td></tr>
          <tr><td>轉入銀行：</td><td>822</td></tr>
          <tr><td>台幣轉入帳號：</td><td>99000*****12</td></tr>
          <tr><td>轉帳金額：</td><td>35,000</td></tr>
          <tr><td>附言欄：</td><td>共用房貸</td></tr>
        </table>
        </body></html>
        """
        res_ok = parse_sc_transfer_tx_html(succeeded_html, owner="Kigo")
        assert len(res_ok.transactions) == 1
        assert res_ok.transactions[0].amount == Decimal("35000")


class TestBug3TransferFilterAndSharedMortgage:
    def test_shared_mortgage_role_kept_and_bare_card_names_filtered(self, tmp_path: Path):
        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="~/.config/gws-kigo",
                    local_inbox_dir="",
                    own_accounts=[OwnAccount(bank_code="052", prefix="00000", last4="1111", label="渣打")],
                ),
                "PY": OwnerConfig(
                    owner="PY",
                    gws_config_dir="~/.config/gws-py",
                    local_inbox_dir="",
                    own_accounts=[
                        OwnAccount(bank_code="807", prefix="20000", last4="4444", label="永豐共用帳戶"),
                        OwnAccount(
                            bank_code="822",
                            prefix="99000",
                            last4="12",
                            label="中國信託房貸戶",
                            role="mortgage",
                        ),
                    ],
                ),
            }
        )
        txs = [
            # Transfer to shared mortgage account MUST be kept!
            ParsedTransaction(
                date="2026-10-10",
                posting_date=None,
                store_name="共用房貸",
                amount=Decimal("35000"),
                currency="TWD",
                source_type="bank_tx",
                bank="渣打銀行",
                account_or_card_last4="1111",
                counterparty_account="822:99000*****12",
            ),
            # Internal transfer to own checking account MUST still be filtered!
            ParsedTransaction(
                date="2026-11-02",
                posting_date=None,
                store_name="轉永豐共用帳戶",
                amount=Decimal("50000"),
                currency="TWD",
                source_type="bank_tx",
                bank="渣打銀行",
                account_or_card_last4="2222",
                counterparty_account="807:20000*****4444",
            ),
            # Bare bank credit card payment MUST be filtered as credit_card_payment!
            ParsedTransaction(
                date="2026-10-20",
                posting_date=None,
                store_name="聯邦信用卡",
                amount=Decimal("20000"),
                currency="TWD",
                source_type="bank_tx",
                bank="渣打銀行",
                account_or_card_last4="1111",
            ),
        ]
        kept, skipped = filter_non_expenses(txs, accounts)
        assert [t.store_name for t in kept] == ["共用房貸"]
        reasons = {t.store_name: r for t, r in skipped}
        assert reasons["轉永豐共用帳戶"].startswith("own_account_transfer:807-")
        assert reasons["聯邦信用卡"] == "credit_card_payment"

        # YAML loader parses role="mortgage" cleanly (and accounts.example.yaml uses it)
        sample_yaml = tmp_path / "accounts.yaml"
        sample_yaml.write_text(
            "schema_version: 1\nowners:\n  PY:\n    own_accounts:\n"
            '      - { bank_code: "822", prefix: "99000", last4: "12", label: "房貸戶", role: "mortgage" }\n',
            encoding="utf-8",
        )
        loaded = load_accounts_config(sample_yaml)
        assert loaded.owners["PY"].own_accounts[0].role == "mortgage"

        example_cfg_path = Path(__file__).resolve().parents[1] / "config" / "accounts.example.yaml"
        example_cfg = load_accounts_config(example_cfg_path)
        ctbc_accs = [a for a in example_cfg.owners["PY"].own_accounts if a.bank_code == "822"]
        assert len(ctbc_accs) == 1
        assert ctbc_accs[0].role == "mortgage"


class TestBug4HsbcMultiAlertDedup:
    def test_hsbc_generic_alert_reconciles_onto_existing_named_provisional_without_dup(self):
        existing = [
            ExistingExpense(
                id="exp-hsbc-named",
                date="2026-10-15",
                store_name="DEMO HOTEL BOOKING",
                amount=Decimal("15800"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant", "source_type": "cc_instant"},
            )
        ]
        generic_second = ParsedTransaction(
            date="2026-10-15",
            posting_date=None,
            store_name="滙豐刷卡消費",
            amount=Decimal("15800"),
            currency="TWD",
            source_type="cc_instant",
            bank="滙豐銀行",
            account_or_card_last4="1234",
        )
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-generic-2",
            transactions=[generic_second],
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-hsbc-named"
        assert plan.reconciles[0].get("new_store_name") is None

    def test_hsbc_duplicate_named_installment_and_online_alerts_reconcile_in_place(self):
        existing = [
            ExistingExpense(
                id="exp-hsbc-online",
                date="2026-10-18",
                store_name="示範購物網",
                amount=Decimal("5200"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={"bank": "滙豐銀行", "parser_id": "hsbc_cc_instant", "source_type": "cc_instant"},
            )
        ]
        installment_alert = ParsedTransaction(
            date="2026-10-18",
            posting_date=None,
            store_name="示範購物網",
            amount=Decimal("5200"),
            currency="TWD",
            source_type="cc_instant",
            bank="滙豐銀行",
            account_or_card_last4="1234",
        )
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-inst-2",
            transactions=[installment_alert],
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-hsbc-online"

    def test_hsbc_parser_handles_inline_online_consumption_without_comma_and_dedups_english_vs_cjk(self):
        html_inline = """
        <html><body>
        <p>親愛的客戶，您好: 您的旅人無限卡末四碼1234，於2026/10/22，有一筆DemoTravel網路消費<新臺幣 TWD>5,588元(此筆已達網路交易單筆新台幣3,000元或當日國外網路交易累計第5筆)。實際商店名稱請以日後帳單所顯示為準</p>
        </body></html>
        """
        res_inline = parse_hsbc_cc_instant_html(html_inline, owner="PY")
        assert len(res_inline.transactions) == 1
        tx_in = res_inline.transactions[0]
        assert tx_in.date == "2026-10-22"
        assert tx_in.amount == Decimal("5588")
        assert tx_in.store_name == "DemoTravel"
        assert tx_in.account_or_card_last4 == "1234"
        assert tx_in.raw_flags.get("hsbc_alert_kind") == "realtime_auth"

        html_installment = """
        <html><body>
        親愛的卡友您好， 您於2026/10/16新增刷卡消費，匯豐提供優惠分期利率。
        本次新增消費金額 NT$11,000 消費商店名稱 示範文教事業股份有 TAICHUNG CITYTW 最高可申辦分期期數 30期
        </body></html>
        """
        res_inst = parse_hsbc_cc_instant_html(html_installment, owner="PY")
        assert len(res_inst.transactions) == 1
        assert res_inst.transactions[0].raw_flags.get("hsbc_alert_kind") == "installment_offer"

        # Existing English realtime_auth ("DEMO EDU") + incoming Chinese installment_offer ("示範文教...")
        existing = [
            ExistingExpense(
                id="exp-hsbc-en",
                date="2026-10-16",
                store_name="DEMO EDU",
                amount=Decimal("11000"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={
                    "bank": "滙豐銀行",
                    "parser_id": "hsbc_cc_instant",
                    "source_type": "cc_instant",
                    "hsbc_alert_kind": "realtime_auth",
                },
            )
        ]
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-hao",
            transactions=res_inst.transactions,
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-hsbc-en"
        assert "示範文教" in (plan.reconciles[0].get("new_store_name") or "")

    def test_hsbc_instant_backfill_reconciles_onto_existing_invoice_only(self):
        existing = [
            ExistingExpense(
                id="exp-inv-oct",
                date="2026-10-12",
                store_name="全聯福利中心 示範門市",
                amount=Decimal("680"),
                paid_by="PY",
                is_reviewed=True,
                einvoice_id="AB10101010",
                reconciliation_status="invoice_only",
                metadata={"source_type": "mof_einvoice"},
            )
        ]
        backfill_tx = ParsedTransaction(
            date="2026-10-12",
            posting_date=None,
            store_name="PX MART",
            amount=Decimal("680"),
            currency="TWD",
            source_type="cc_instant",
            bank="滙豐銀行",
            account_or_card_last4="1234",
            raw_flags={"hsbc_alert_kind": "realtime_auth"},
        )
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-bf",
            transactions=[backfill_tx],
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-inv-oct"
        assert plan.reconciles[0]["new_status"] == "provisional"


class TestBug5TaishinBankMultilineRemarks:
    def test_taishin_bank_stmt_multiline_remarks_do_not_bleed_into_previous_row(self):
        ts_bank = """
                                  台 新 銀 行 綜  合 對 帳 單                   2026年07月
       新臺幣帳戶概要區
       新臺幣活存_母帳戶     288810****1234                             $159,886  Richart
       合計                                                      $159,886
       新臺幣帳戶的往來明細
          帳號       日期     摘要   支票號碼  支出金額     存入金額     帳戶餘額         備註
                                                                                   數位跨行005-00009999**
       288810****1234 2026/07/20 CD轉出   $50,000          $159,901
                                                                                   **8888 測試轉帳備註
                                                                                   數位跨行005-00009999**
       288810****1234 2026/07/20 跨轉手續費    $15            $159,886
       外幣帳戶的往來明細
        """
        res = parse_taishin_bank_stmt_text(ts_bank, owner="Kigo")
        assert res.checksum_ok is True
        assert len(res.transactions) == 2
        tx0, tx1 = res.transactions
        assert tx0.amount == Decimal("50000")
        assert "**8888 測試轉帳備註" in tx0.store_name
        assert tx0.store_name.count("數位跨行005-00009999**") == 1
        assert tx0.counterparty_account == "005:00009999**"
        assert tx1.amount == Decimal("15")
        assert "數位跨行005-00009999**" in tx1.store_name


class TestBug6UberEatsThreeWayAndCutover:
    def test_uber_eats_three_way_reconciliation_and_no_false_positive_on_unrelated_restaurant(self):
        existing = [
            ExistingExpense(
                id="exp-uber-1",
                date="2026-05-19",
                store_name="優步－示範蒸餃館",
                amount=Decimal("327"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"source_type": "cc_stmt", "bank": "台新銀行"},
            ),
            ExistingExpense(
                id="exp-uber-2",
                date="2026-11-20",
                store_name="優步福爾摩沙股份有限公司",
                amount=Decimal("274"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="statement_only",
                metadata={"source_type": "cc_stmt", "bank": "台新銀行"},
            ),
        ]
        inv_txs = [
            # Pair summing to 327 (316 + 11)
            ParsedTransaction(
                date="2026-05-19",
                posting_date=None,
                store_name="示範蒸餃館",
                amount=Decimal("316"),
                currency="TWD",
                source_type="mof_einvoice",
                einvoice_id="UE00000001",
                items=[{"name": "蒸餃", "subtotal": 316}],
            ),
            ParsedTransaction(
                date="2026-05-19",
                posting_date=None,
                store_name="優食台灣股份有限公司",
                amount=Decimal("11"),
                currency="TWD",
                source_type="mof_einvoice",
                einvoice_id="UE00000002",
                items=[{"name": "服務費", "subtotal": 11}],
            ),
            # Solo platform fee on UTC+1 day matching exp-uber-2 (274)
            ParsedTransaction(
                date="2026-11-21",
                posting_date=None,
                store_name="優食台灣股份有限公司",
                amount=Decimal("14"),
                currency="TWD",
                source_type="mof_einvoice",
                einvoice_id="UE00000003",
                items=[{"name": "服務費", "subtotal": 14}],
            ),
            # Unrelated restaurant on same day as exp-uber-2 (270 + 14 = 284 != 274!) -> MUST stay standalone!
            ParsedTransaction(
                date="2026-11-20",
                posting_date=None,
                store_name="示範三明治企業社",
                amount=Decimal("270"),
                currency="TWD",
                source_type="mof_einvoice",
                einvoice_id="UE00000004",
                items=[{"name": "潛艇堡", "subtotal": 270}],
            ),
        ]
        plan = reconcile_source(
            parser_id="mof_einvoice",
            owner="PY",
            period_or_ext="2026-11",
            transactions=inv_txs,
            existing_expenses=existing,
            rules=_rules(),
        )
        # Only unrelated restaurant (270) should be inserted as non-duplicate!
        assert len(plan.inserts) == 1
        assert plan.inserts[0]["einvoice_id"] == "UE00000004"
        assert plan.inserts[0]["is_duplicate"] is False
        reconciled_einvs = {r["einvoice_id"] for r in plan.reconciles}
        assert reconciled_einvs == {"UE00000001", "UE00000002", "UE00000003"}

    def test_cli_cutover_date_skips_pre_april_transactions_by_default(self):
        fake_repo = MagicMock()
        fake_repo.ingest_source_batch.return_value = {"source_id": "src-cut", "inserted": 1, "reconciled": 0}
        fake_repo.get_existing_expenses.return_value = []
        accounts = AccountsConfig(
            owners={
                "PY": OwnerConfig(owner="PY", gws_config_dir="~/.config/gws-py", local_inbox_dir="")
            }
        )
        parsed = StatementResult(
            parser_id="taishin_cc_stmt",
            owner="PY",
            statement_period="2026-04",
            transactions=[
                ParsedTransaction(
                    date="2026-03-31",
                    posting_date="2026-04-02",
                    store_name="舊帳測試商店",
                    amount=Decimal("1000"),
                    currency="TWD",
                    source_type="cc_stmt",
                    bank="台新銀行",
                ),
                ParsedTransaction(
                    date="2026-04-01",
                    posting_date="2026-04-03",
                    store_name="新期邊界商店",
                    amount=Decimal("2000"),
                    currency="TWD",
                    source_type="cc_stmt",
                    bank="台新銀行",
                ),
            ],
            checksums=[make_checksum("台新信用卡本期新增", "TWD", Decimal("3000"), Decimal("3000"))],
        )
        health = {"sources_processed": 0, "expenses_inserted": 0, "expenses_reconciled": 0, "failures": []}
        st, partial, _, _ = cli._ingest_parsed_result(
            parsed=parsed,
            src_base={"channel": "gmail", "owner": "PY", "external_id": "m-cut", "attachment_index": 0, "parser_id": "taishin_cc_stmt"},
            period_or_ext="2026-04",
            label="cutover test",
            owner_cfg=accounts.owners["PY"],
            accounts=accounts,
            rules=_rules(),
            repo=fake_repo,
            existing=[],
            categories=[],
            goals=[],
            recent_reviewed=[],
            use_llm=False,
            gemini_key=None,
            dry_run=False,
            allow_checksum_mismatch=False,
            health=health,
        )
        assert st == "processed"
        assert partial is False
        _, inserts_arg, _ = fake_repo.ingest_source_batch.call_args.args
        assert len(inserts_arg) == 1
        assert inserts_arg[0]["date"] == "2026-04-01"
        assert inserts_arg[0]["store_name"] == "新期邊界商店"

    def test_reconcile_source_skips_already_dismissed_einvoice_ids(self):
        tx = ParsedTransaction(
            date="2026-09-30",
            posting_date=None,
            store_name="優食台灣股份有限公司",
            amount=Decimal("24"),
            currency="TWD",
            source_type="mof_einvoice",
            einvoice_id="TEST000001",
        )
        plan = reconcile_source(
            parser_id="mof_einvoice",
            owner="PY",
            period_or_ext="2026-09",
            transactions=[tx],
            existing_expenses=[],
            rules=_rules(),
            known_einvoice_ids={"TEST000001"},
        )
        assert plan.inserts == []
        assert plan.reconciles == []

    def test_hsbc_generic_wanglu_placeholder_reconciles_within_1_twd_fx_rounding(self):
        existing = [
            ExistingExpense(
                id="exp-wanglu-7319",
                date="2026-09-25",
                store_name="網路",
                amount=Decimal("7319"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={
                    "bank": "滙豐銀行",
                    "parser_id": "hsbc_cc_instant",
                    "source_type": "cc_instant",
                    "hsbc_alert_kind": "realtime_auth",
                },
            )
        ]
        inst_tx = ParsedTransaction(
            date="2026-09-25",
            posting_date=None,
            store_name="DEMO SHOP TOKYO",
            amount=Decimal("7320"),
            currency="TWD",
            source_type="cc_instant",
            bank="滙豐銀行",
            raw_flags={"hsbc_alert_kind": "installment_offer"},
        )
        plan = reconcile_source(
            parser_id="hsbc_cc_instant",
            owner="PY",
            period_or_ext="msg-hsbc-fx1",
            transactions=[inst_tx],
            existing_expenses=existing,
            rules=_rules(),
        )
        assert len(plan.inserts) == 0
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-wanglu-7319"
        assert plan.reconciles[0]["new_store_name"] == "DEMO SHOP TOKYO"
