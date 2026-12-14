"""TDD tests (100% synthetic anonymized fixtures) for couple-to-couple settlement automation & Richart XLS."""

from __future__ import annotations

import argparse
from decimal import Decimal
import io
from unittest.mock import MagicMock, patch
import zipfile

from finance_ingest import cli
from finance_ingest.config import AccountsConfig, OwnAccount, OwnerConfig, RulesConfig
from finance_ingest.parsers.base import ParsedTransaction, StatementResult
from finance_ingest.parsers.taishin import parse_richart_xls_bytes
from finance_ingest.router import route_gmail_message
from finance_ingest.transfer_filter import classify_transfer, partition_transactions


def _sample_accounts() -> AccountsConfig:
    return AccountsConfig(
        owners={
            "Kigo": OwnerConfig(
                owner="Kigo",
                gws_config_dir="",
                local_inbox_dir="",
                keychain_keys={"id_upper": "kigo_id_upper"},
                own_accounts=[
                    OwnAccount(bank_code="052", last4="1111", label="SC-K", prefix="11111"),
                    OwnAccount(bank_code="812", last4="2222", label="TS-K", prefix="22222"),
                    OwnAccount(bank_code="807", last4="333", label="SP-K", prefix="33333"),
                ],
                masked_names=["王○明", "王小明"],
            ),
            "PY": OwnerConfig(
                owner="PY",
                gws_config_dir="",
                local_inbox_dir="",
                keychain_keys={"id_upper": "py_id_upper"},
                own_accounts=[
                    OwnAccount(bank_code="052", last4="4444", label="SC-P", prefix="44444"),
                    OwnAccount(bank_code="812", last4="5555", label="TS-P", prefix="55555"),
                    OwnAccount(bank_code="822", last4="99", label="房貸戶", prefix="66666", role="mortgage"),
                ],
                masked_names=["林○華", "林小華"],
            ),
        }
    )


def _empty_rules() -> RulesConfig:
    return RulesConfig(
        store_aliases={},
        multi_category_merchants=[],
        classification_rules=[],
        recurring_rules=[],
    )


class TestCoupleSettlementClassification:
    def test_distinguishes_self_transfer_vs_couple_settlement_vs_mortgage_vs_third_party_memo(self):
        accounts = _sample_accounts()

        # 1. PY -> Kigo checking account (even with 卡費 in memo!) => couple_settlement (PY -> Kigo)
        tx_py_to_kigo_acct = ParsedTransaction(
            date="2026-06-03",
            posting_date=None,
            store_name="幫付大戶卡費",
            amount=Decimal("50000"),
            currency="TWD",
            source_type="bank_tx",
            bank="台新銀行",
            counterparty_account="807:3333300000333",
        )
        disp, _, partner = classify_transfer(tx_py_to_kigo_acct, accounts, owner="PY")
        assert disp == "couple_settlement"
        assert partner == "Kigo"

        # 2. Kigo -> PY by official counterparty_name => couple_settlement (Kigo -> PY)
        tx_kigo_to_py_name = ParsedTransaction(
            date="2026-07-01",
            posting_date=None,
            store_name="還款",
            amount=Decimal("5000"),
            currency="TWD",
            source_type="bank_tx",
            bank="渣打銀行",
            counterparty_account="812:0055555000005555",
            counterparty_name="林○華",
        )
        disp2, _, partner2 = classify_transfer(tx_kigo_to_py_name, accounts, owner="Kigo")
        assert disp2 == "couple_settlement"
        assert partner2 == "PY"

        # 3. PY -> PY own account => self_transfer
        tx_py_self = ParsedTransaction(
            date="2026-06-02",
            posting_date=None,
            store_name="轉渣打",
            amount=Decimal("30000"),
            currency="TWD",
            source_type="bank_tx",
            bank="台新銀行",
            counterparty_account="052:0000444440004444",
        )
        disp3, _, partner3 = classify_transfer(tx_py_self, accounts, owner="PY")
        assert disp3 == "self_transfer"
        assert partner3 is None

        # 4. Transfer to shared mortgage account (role="mortgage") => real expense (NEVER settlement)
        tx_mortgage = ParsedTransaction(
            date="2026-06-17",
            posting_date=None,
            store_name="中信房貸",
            amount=Decimal("41000"),
            currency="TWD",
            source_type="bank_stmt",
            bank="台新銀行",
            counterparty_account="822:0000666660000099",
        )
        disp4, _, partner4 = classify_transfer(tx_mortgage, accounts, owner="PY")
        assert disp4 == "expense"
        assert partner4 is None

        # 5. Edge case: third-party vendor whose memo mentions partner's name (counterparty_name is None) => expense!
        tx_vendor_memo = ParsedTransaction(
            date="2026-04-02",
            posting_date=None,
            store_name="林小華裝潢尾款",
            amount=Decimal("38000"),
            currency="TWD",
            source_type="bank_tx",
            bank="渣打銀行",
            counterparty_account="147:0000000000009876",
            counterparty_name=None,
        )
        disp5, _, partner5 = classify_transfer(tx_vendor_memo, accounts, owner="Kigo")
        assert disp5 == "expense"
        assert partner5 is None

        kept, self_skips, settlements = partition_transactions(
            [tx_py_to_kigo_acct, tx_py_self, tx_mortgage],
            accounts,
            owner="PY",
        )
        assert len(kept) == 1 and kept[0].store_name == "中信房貸"
        assert len(self_skips) == 1 and self_skips[0][0].store_name == "轉渣打"
        assert len(settlements) == 1 and settlements[0][2] == "Kigo"

    def test_zero_padded_interbank_account_matches_prefix_and_short_last4(self):
        accounts = AccountsConfig(
            owners={
                "Kigo": OwnerConfig(
                    owner="Kigo",
                    gws_config_dir="",
                    local_inbox_dir="",
                    keychain_keys={},
                    own_accounts=[
                        OwnAccount(bank_code="807", prefix="88888", last4="555", label="Kigo DAWHO"),
                    ],
                ),
                "PY": OwnerConfig(
                    owner="PY",
                    gws_config_dir="",
                    local_inbox_dir="",
                    keychain_keys={},
                    own_accounts=[
                        OwnAccount(bank_code="081", prefix="77777", last4="88", label="PY HSBC"),
                    ],
                ),
            }
        )
        tx_self = ParsedTransaction(
            date="2026-08-04",
            posting_date=None,
            store_name="匯豐 081-0000777771234588",
            amount=Decimal("100000"),
            currency="TWD",
            source_type="bank_stmt",
            bank="台新銀行",
            counterparty_account="081:0000777771234588",
        )
        disp, reason, partner = classify_transfer(tx_self, accounts, owner="PY")
        assert disp == "self_transfer"
        assert partner is None
        assert reason and "own_account_transfer" in reason

        tx_partner = ParsedTransaction(
            date="2026-08-05",
            posting_date=None,
            store_name="轉帳 807-00888881234555",
            amount=Decimal("20000"),
            currency="TWD",
            source_type="bank_stmt",
            bank="台新銀行",
            counterparty_account="807:00888881234555",
        )
        disp2, reason2, partner2 = classify_transfer(tx_partner, accounts, owner="PY")
        assert disp2 == "couple_settlement"
        assert partner2 == "Kigo"
        assert reason2 and "couple_account_transfer" in reason2


class TestRichartXlsRouterAndParser:
    def test_routes_richart_zip_email_to_taishin_richart_xls(self):
        assert route_gmail_message(
            "richart@richart.tw",
            "Richart 帳務明細",
            ["Richart帳務明細.zip"],
        ) == "taishin_richart_xls"
        # Login notifications from richart@richart.tw remain excluded
        assert route_gmail_message(
            "richart@richart.tw",
            "[Richart通知] APP成功登入囉!",
            [],
        ) == "excluded_list"

    def test_parses_richart_xls_account_sheet_skips_subaccount_flags_cc_bill_and_verifies_balance(self):
        # Build a synthetic Richart workbook in memory via a lightweight mock matching xlrd sheet contract
        rows = [
            ["入帳日期", "帳戶餘額", "金額", "摘要", "類別", "備註", "備忘錄"],
            ["2026/06/20", "NT$10,000", "-NT$41,000", "跨行轉出", "其他", "示範房貸822-0000666660000099", "-"],
            ["2026/06/18", "NT$51,000", "-NT$50,000", "跨行轉出", "其他", "伴侶渣打052-0000111110001111", "-"],
            ["2026/06/15", "NT$101,000", "-NT$2,500", "信用卡費", "其他", "台新銀行", "-"],
            ["2026/06/12", "NT$103,500", "-NT$20,000", "存入子帳戶", "不列入消費分析", "存錢罐0055555800009999", "-"],
            ["2026/06/10", "NT$123,500", "-NT$12,000", "自行轉出", "其他", "0022222000002222", "-"],
            ["2026/06/05", "NT$135,500", "NT$100,000", "存款轉入", "收入", "052-0000444440004444", "-"],
            ["2026/06/01", "NT$35,500", "-NT$5,000", "跨行轉出", "其他", "示範藥局808-0000999998001234", "-"],
        ]

        fake_sheet = MagicMock()
        fake_sheet.name = "帳戶明細"
        fake_sheet.nrows = len(rows)
        fake_sheet.ncols = 7
        fake_sheet.cell_value.side_effect = lambda r, c: rows[r][c]

        fake_cc_sheet = MagicMock()
        fake_cc_sheet.name = "信用卡明細"
        fake_cc_sheet.nrows = 2
        fake_cc_sheet.ncols = 8

        fake_wb = MagicMock()
        fake_wb.sheets.return_value = [fake_cc_sheet, fake_sheet]

        with patch("finance_ingest.parsers.taishin._open_xls_workbook", return_value=fake_wb):
            res = parse_richart_xls_bytes(b"synthetic-xls", owner="PY")

        assert res.parser_id == "taishin_richart_xls"
        assert res.owner == "PY"
        assert res.statement_period == "2026-06"
        assert res.checksum_ok is True
        # Outflows exclude 存入子帳戶 (subaccount internal) and income rows; include 5 real/transfer/cc outflows
        assert len(res.transactions) == 5

        by_amt = {t.amount: t for t in res.transactions}
        assert by_amt[Decimal("41000")].counterparty_account == "822:0000666660000099"
        assert by_amt[Decimal("50000")].counterparty_account == "052:0000111110001111"
        assert by_amt[Decimal("12000")].counterparty_account == "812:0022222000002222"
        assert by_amt[Decimal("2500")].raw_flags.get("is_credit_card_payment") is True
        assert by_amt[Decimal("5000")].store_name.startswith("示範藥局")

        # Integration check with partition_transactions:
        # 50,000 & 12,000 => couple_settlement (PY -> Kigo)
        # 2,500 => self_transfer (credit_card_payment)
        # 41,000 (mortgage) & 5,000 (pharmacy) => real expenses!
        kept, self_skips, settlements = partition_transactions(res.transactions, _sample_accounts(), owner="PY")
        assert sorted(t.amount for t in kept) == [Decimal("5000"), Decimal("41000")]
        assert [t.amount for t, _ in self_skips] == [Decimal("2500")]
        assert sorted(t.amount for t, _, _ in settlements) == [Decimal("12000"), Decimal("50000")]

    def test_richart_xls_empty_or_missing_sheet_returns_empty_result(self):
        fake_wb = MagicMock()
        fake_wb.sheets.return_value = []
        with patch("finance_ingest.parsers.taishin._open_xls_workbook", return_value=fake_wb):
            res = parse_richart_xls_bytes(b"empty", owner="PY")
        assert res.transactions == []
        assert res.checksum_ok is None


class TestAutoCoupleSettlementCliIntegration:
    def test_cli_records_couple_settlement_and_dedups_against_manual_settlement(self):
        accounts = _sample_accounts()
        py_cfg = accounts.owners["PY"]
        parsed = StatementResult(
            parser_id="sc_transfer_tx",
            owner="PY",
            statement_period="2026-06",
            transactions=[
                ParsedTransaction(
                    date="2026-06-03",
                    posting_date=None,
                    store_name="轉給伴侶清帳",
                    amount=Decimal("50000"),
                    currency="TWD",
                    source_type="bank_tx",
                    bank="渣打銀行",
                    counterparty_account="052:0000111110001111",
                ),
                # Already manually recorded within ±2 days (2026-07-09) => must be deduped
                ParsedTransaction(
                    date="2026-07-10",
                    posting_date=None,
                    store_name="已手動登錄清帳",
                    amount=Decimal("20000"),
                    currency="TWD",
                    source_type="bank_tx",
                    bank="渣打銀行",
                    counterparty_account="052:0000111110001111",
                ),
                # Pre-cutover couple transfer must be skipped by cutover_date="2026-04-01"
                ParsedTransaction(
                    date="2026-03-18",
                    posting_date=None,
                    store_name="舊期清帳",
                    amount=Decimal("50000"),
                    currency="TWD",
                    source_type="bank_tx",
                    bank="渣打銀行",
                    counterparty_account="052:0000111110001111",
                ),
            ],
        )
        repo = MagicMock()
        repo.get_classification_rules.return_value = []
        repo.get_recurring_bills.return_value = []
        repo.get_existing_expenses.return_value = []
        repo.get_existing_settlements.return_value = [
            {
                "id": "manual-settle-1",
                "settlement_date": "2026-07-09",
                "amount": 20000,
                "payer": "PY",
                "payee": "Kigo",
                "source_fingerprint": None,
            }
        ]
        repo.upsert_couple_settlement.return_value = True
        repo.ingest_source_batch.return_value = {"inserted": 0, "reconciled": 0}

        health = {
            "sources_processed": 0,
            "expenses_inserted": 0,
            "expenses_reconciled": 0,
            "settlements_inserted": 0,
            "failures": [],
        }
        status, partial, _, _ = cli._ingest_parsed_result(
            parsed=parsed,
            src_base={
                "channel": "gmail",
                "owner": "PY",
                "external_id": "msg-settle-1",
                "attachment_index": 0,
                "parser_id": "sc_transfer_tx",
                "subject_or_filename": "transfer",
            },
            period_or_ext="msg-settle-1",
            label="transfer",
            owner_cfg=py_cfg,
            accounts=accounts,
            rules=_empty_rules(),
            repo=repo,
            existing=[],
            categories=[],
            goals=[],
            recent_reviewed=[],
            use_llm=False,
            gemini_key=None,
            dry_run=False,
            allow_checksum_mismatch=False,
            health=health,
            cutover_date="2026-04-01",
        )
        assert partial is False
        assert status == "processed"
        repo.upsert_couple_settlement.assert_called_once()
        payload = repo.upsert_couple_settlement.call_args.args[0]
        assert payload["payer"] == "PY"
        assert payload["payee"] == "Kigo"
        assert payload["settlement_date"] == "2026-06-03"
        assert payload["amount"] == 50000.0
        assert payload["project_label"] == "all"
        assert payload["source_fingerprint"].startswith("v1:settlement:PY->Kigo:2026-06-03:5000000:")
        assert health["settlements_inserted"] == 1

    def test_richart_rolling_export_has_stable_fingerprint_and_skips_existing_rows(self) -> None:
        from finance_ingest.reconciler import ExistingExpense, reconcile_source

        tx = ParsedTransaction(
            date="2026-06-17",
            posting_date=None,
            store_name="房貸 (822-0000000000009999)",
            amount=Decimal("41000"),
            currency="TWD",
            source_type="bank_stmt",
            bank="台新銀行",
            counterparty_account="822:0000000000009999",
        )
        plan_dec = reconcile_source(
            transactions=[tx],
            existing_expenses=[],
            owner="PY",
            parser_id="taishin_richart_xls",
            period_or_ext="2026-12",
            rules=_empty_rules(),
        )
        plan_jan = reconcile_source(
            transactions=[tx],
            existing_expenses=[],
            owner="PY",
            parser_id="taishin_richart_xls",
            period_or_ext="2027-01",
            rules=_empty_rules(),
        )
        assert len(plan_dec.inserts) == 1
        assert len(plan_jan.inserts) == 1
        # Rolling multi-month export must produce period-invariant fingerprint keyed on tx month
        assert plan_dec.inserts[0]["source_fingerprint"] == plan_jan.inserts[0]["source_fingerprint"]

        # When the same Richart row is already in expenses, a subsequent rolling export skips it cleanly
        existing_row = ExistingExpense(
            id="exp-richart-1",
            date="2026-06-17",
            store_name="房貸 (822-0000000000009999)",
            amount=Decimal("41000"),
            paid_by="PY",
            is_reviewed=False,
            einvoice_id=None,
            reconciliation_status="statement_only",
            metadata={"parser_id": "taishin_richart_xls", "bank": "台新銀行"},
        )
        plan_overlap = reconcile_source(
            transactions=[tx],
            existing_expenses=[existing_row],
            owner="PY",
            parser_id="taishin_richart_xls",
            period_or_ext="2027-01",
            rules=_empty_rules(),
        )
        assert plan_overlap.inserts == []
        assert plan_overlap.reconciles == []
