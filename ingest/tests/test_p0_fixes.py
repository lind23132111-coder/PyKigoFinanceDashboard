"""TDD tests (100% synthetic anonymized fixtures) for P0-2 (hsbc_cc_local) and P0-3 (SC Type3 reversals)."""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from finance_ingest import cli
from finance_ingest.config import AccountsConfig, OwnerConfig, RulesConfig
from finance_ingest.keychain import InvalidPdfPasswordError
from finance_ingest.parsers.hsbc import is_hsbc_cc_pdf_text, parse_hsbc_cc_local_text
from finance_ingest.parsers.sc import parse_sc_bank_stmt_text
from finance_ingest.reconciler import ExistingExpense, reconcile_source


def _empty_rules() -> RulesConfig:
    return RulesConfig(
        store_aliases={"優食台灣": "uber eats"},
        multi_category_merchants=[],
        classification_rules=[],
        recurring_rules=[],
    )


class TestP02HsbcCcLocalParser:
    def test_detects_hsbc_cc_pdf_and_rejects_checking_only_or_fubon_or_empty(self):
        cc_sample = (
            "滙豐(台灣)商業銀行 信用卡電子帳單\n"
            "旅人無限卡 4000XXXXXXXX9999\n"
            "帳單月份：2026年07月\n"
            "本期新增消費總額 NT$ 4,500\n"
        )
        checking_only = (
            "滙豐(台灣)商業銀行 運籌理財對帳單\n"
            "新臺幣活期存款 700-12XXXX-999\n"
            "09/06/2026 承前結餘 50,000\n"
            "結餘 50,000\n"
        )
        fubon_sample = "台北富邦銀行 信用卡對帳單 本期新增消費總額 1,000\n"

        assert is_hsbc_cc_pdf_text(cc_sample) is True
        assert is_hsbc_cc_pdf_text(checking_only) is False
        assert is_hsbc_cc_pdf_text(fubon_sample) is False
        assert is_hsbc_cc_pdf_text("") is False

    def test_parses_hsbc_cc_local_ad_and_ddmmyyyy_with_cr_refund_installment_and_checksum(self):
        sample_pdf = "\n".join(
            [
                "滙豐(台灣)商業銀行 信用卡月結單",
                "帳單結帳日 15/08/2026",
                "旅人無限卡 4000XXXXXXXX8888",
                "前期未繳金額 12,000",
                "本期已繳金額 -12,000",
                "消費日 入帳日 交易說明 新臺幣金額",
                "2026/07/20 2026/07/22 示範量販百貨 3,200",
                "25/07/2026 27/07/2026 示範咖啡廳 第 2/6 期 600",
                "28/07/2026 30/07/2026 示範網購退款 800 CR",
                "2026/08/01 2026/08/02 感謝您的繳款 -12,000",
                "未到期分期餘額明細",
                "2026/08/05 2026/08/06 不應解析未到期 9,999",
                "本期新增消費總額 NT$ 3,000",
            ]
        )
        res = parse_hsbc_cc_local_text(sample_pdf, owner="PY")
        assert res.parser_id == "hsbc_cc_local"
        assert res.owner == "PY"
        assert res.statement_period == "2026-08"
        assert res.checksum_ok is True
        assert len(res.checksums) == 1
        assert res.checksums[0].expected_total == Decimal("3000")
        assert res.checksums[0].computed_total == Decimal("3000")
        assert len(res.transactions) == 3

        assert res.transactions[0].date == "2026-07-20"
        assert res.transactions[0].amount == Decimal("3200")
        assert res.transactions[0].source_type == "cc_stmt"
        assert res.transactions[0].bank == "滙豐銀行"
        assert res.transactions[0].account_or_card_last4 == "8888"

        assert res.transactions[1].date == "2026-07-25"
        assert res.transactions[1].amount == Decimal("600")
        assert res.transactions[1].raw_flags.get("is_installment") == "2/6"

        assert res.transactions[2].date == "2026-07-28"
        assert res.transactions[2].amount == Decimal("-800")

    def test_flags_checksum_mismatch_when_total_differs_and_handles_empty_text(self):
        bad_pdf = "\n".join(
            [
                "滙豐(台灣)商業銀行 信用卡帳單 2026年07月",
                "2026/07/10 2026/07/12 示範餐廳 1,500",
                "本期新增消費總額 2,500",
            ]
        )
        res = parse_hsbc_cc_local_text(bad_pdf, owner="PY")
        assert res.checksum_ok is False
        assert res.checksums[0].expected_total == Decimal("2500")
        assert res.checksums[0].computed_total == Decimal("1500")

        empty_res = parse_hsbc_cc_local_text("", owner="PY")
        assert empty_res.transactions == []
        assert empty_res.checksum_ok is None

        zero_pdf = "滙豐(台灣)商業銀行 信用卡帳單 2026年07月\n本期新增消費總額 NT$ 0\n"
        with patch("finance_ingest.parsers.hsbc.log_layout_mismatch") as mock_mismatch:
            zero_res = parse_hsbc_cc_local_text(zero_pdf, owner="PY")
        assert zero_res.transactions == []
        assert zero_res.checksum_ok is True
        mock_mismatch.assert_not_called()

    def test_hsbc_cc_local_reconciles_and_dedups_against_existing_hsbc_cc_instant(self):
        existing = [
            ExistingExpense(
                id="exp-inst-1",
                date="2026-07-20",
                store_name="示範量販百貨",
                amount=Decimal("3200"),
                paid_by="PY",
                is_reviewed=False,
                einvoice_id=None,
                reconciliation_status="provisional",
                metadata={
                    "source_type": "cc_instant",
                    "bank": "滙豐銀行",
                    "account_or_card_last4": "8888",
                },
            )
        ]
        sample_pdf = "\n".join(
            [
                "滙豐(台灣)商業銀行 信用卡帳單 2026年08月",
                "末四碼 8888",
                "2026/07/20 2026/07/22 示範量販百貨 3,200",
                "2026/07/24 2026/07/26 示範書店 450",
                "本期新增消費總額 3,650",
            ]
        )
        parsed = parse_hsbc_cc_local_text(sample_pdf, owner="PY")
        plan = reconcile_source(
            parser_id="hsbc_cc_local",
            owner="PY",
            period_or_ext="2026-08",
            transactions=parsed.transactions,
            existing_expenses=existing,
            rules=_empty_rules(),
        )
        assert len(plan.reconciles) == 1
        assert plan.reconciles[0]["target_expense_id"] == "exp-inst-1"
        assert len(plan.inserts) == 1
        assert plan.inserts[0]["store_name"] == "示範書店"

    def test_local_folder_dispatches_hsbc_cc_local_with_hsbc_stmt_password_fallback(self, tmp_path: Path):
        pdf_file = tmp_path / "hsbc_2026_07.pdf"
        pdf_file.write_bytes(b"%PDF-1.4 synthetic-hsbc-cc")

        owner_cfg = OwnerConfig(
            owner="PY",
            gws_config_dir="",
            local_inbox_dir=str(tmp_path),
            keychain_keys={"id_upper": "py_id_upper", "hsbc_stmt": "py_hsbc_stmt"},
            own_accounts=[],
            masked_names=[],
        )
        accounts = AccountsConfig(owners={"PY": owner_cfg})
        args = argparse.Namespace(
            dry_run=False,
            reprocess_failed=False,
            allow_checksum_mismatch=False,
            cutover_date="2026-04-01",
        )
        repo = MagicMock()
        repo.get_processed_content_hashes.return_value = {}
        repo.get_classification_rules.return_value = []
        repo.get_confirmed_recurring_bills.return_value = []
        repo.get_existing_expenses.return_value = []
        repo.ingest_source_batch.return_value = {"inserted": 1, "reconciled": 0}

        hsbc_text = (
            "滙豐(台灣)商業銀行 信用卡帳單 2026年07月\n"
            "末四碼 8888\n"
            "2026/07/10 2026/07/12 示範百貨 1,200\n"
            "本期新增消費總額 1,200\n"
        )

        def fake_get_secret(key: str, **kwargs):
            return {"py_id_upper": "WRONG_ID_PWD", "py_hsbc_stmt": "RIGHT_HSBC_PWD"}[key]

        def fake_extract(_bytes: bytes, password: str | None = None) -> str:
            if password == "RIGHT_HSBC_PWD":
                return hsbc_text
            raise InvalidPdfPasswordError("bad password")

        health = {"sources_processed": 0, "expenses_inserted": 0, "expenses_reconciled": 0, "failures": []}
        with (
            patch.object(cli, "get_secret", side_effect=fake_get_secret),
            patch.object(cli, "extract_pdf_text_in_memory", side_effect=fake_extract),
        ):
            partial, stmt_ins, _ = cli._run_local_folder_for_owner(
                owner_cfg=owner_cfg,
                args=args,
                scoped_source=None,
                processed_map={},
                accounts=accounts,
                rules=_empty_rules(),
                repo=repo,
                existing=[],
                categories=[{"id": "cat-1", "name": "其他"}],
                goals=[],
                recent_reviewed=[],
                use_llm=False,
                gemini_key=None,
                health=health,
            )

        assert partial is False
        assert stmt_ins is True
        assert health["failures"] == []
        repo.ingest_source_batch.assert_called_once()
        src_arg = repo.ingest_source_batch.call_args.args[0]
        assert src_arg["parser_id"] == "hsbc_cc_local"
        assert src_arg["status"] == "processed"
        assert src_arg["checksum_ok"] is True


class TestP03ScType3ReversalFix:
    def test_handles_failed_transfer_negative_reversal_and_retry_with_exact_checksums(self):
        # Synthetic anonymized Standard Chartered /Type3 statement with failed transfer + same-day reversal + retry
        stmt_text = "\n".join(
            [
                "                                                               2026/05/16~2026/06/15",
                "     2026/05/20                                                           10,000.00",
                "                 0000000*****1234   5,000.00         TWD  2026/05/29 ACH    15,000.00",
                "                 0000000*****1234            1,000.00 TWD 2026/06/01        14,000.00",
                "                 0000000*****1234            2,500.00 TWD 2026/06/02        11,500.00",
                "                 0000000*****1234           -2,500.00 TWD 2026/06/02        14,000.00",
                "                 0000000*****1234            2,500.00 TWD 2026/06/02        11,500.00",
                "     2026/06/08                   5,000.00   3,500.00                       11,500.00",
            ]
        )
        res = parse_sc_bank_stmt_text(stmt_text, owner="PY")
        assert res.parser_id == "sc_bank_stmt"
        assert res.statement_period == "2026-06"
        assert res.checksum_ok is True
        assert len(res.checksums) == 3
        for cs in res.checksums:
            assert cs.passed is True, f"Failed checksum: {cs}"

        # Failed transfer (2,500) + immediate same-day reversal (-2,500) cancel out, leaving 1,000 + 2,500
        assert [(t.date, t.amount) for t in res.transactions] == [
            ("2026-06-01", Decimal("1000.00")),
            ("2026-06-02", Decimal("2500.00")),
        ]

    def test_preserves_standalone_negative_outflow_reversal_from_earlier_date(self):
        # Edge case: negative outflow reversal with no matching positive debit on the same day
        stmt_text = "\n".join(
            [
                "                                                               2026/06/16~2026/07/15",
                "     2026/06/20                                                           20,000.00",
                "                 0000000*****1234            4,000.00 TWD 2026/06/25        16,000.00",
                "                 0000000*****1234           -1,500.00 TWD 2026/07/01        17,500.00",
                "     2026/07/02                       0.00   2,500.00                       17,500.00",
            ]
        )
        res = parse_sc_bank_stmt_text(stmt_text, owner="PY")
        assert res.checksum_ok is True
        assert [(t.date, t.amount) for t in res.transactions] == [
            ("2026-06-25", Decimal("4000.00")),
            ("2026-07-01", Decimal("-1500.00")),
        ]

