"""TDD tests for recurring/fixed expense frequency detection and non-destructive upsert."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import pytest

from finance_ingest.recurring_detector import (
    DetectedBill,
    RecurringEvent,
    compute_next_expected_date,
    detect_recurring_bills,
    merge_detected_with_existing,
)


def test_detects_housing_monthly_bimonthly_quarterly_annual_and_installment_bills():
    events = [
        # 1. Housing/Mortgage monthly transfer (4 cycles, ~30d)
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸轉帳", "2026-08-10", Decimal("45000"), counterparty_account="822:00000*****12"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸轉帳", "2026-09-10", Decimal("45000"), counterparty_account="822:00000*****12"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸轉帳", "2026-10-10", Decimal("45000"), counterparty_account="822:00000*****12"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸轉帳", "2026-11-10", Decimal("45000"), counterparty_account="822:00000*****12"),
        # 2. Bi-monthly electricity (61d gap)
        RecurringEvent("Kigo", "sinopac_cc_stmt", "台電公司電費 00000XXX111", "2026-05-30", Decimal("3200")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "台電公司電費 00000XXX111", "2026-07-30", Decimal("4800")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "台電公司電費 00000XXX111", "2026-09-30", Decimal("3600")),
        # 3. Quarterly community HOA fee (~91d gap)
        RecurringEvent("PY", "sc_transfer_tx", "社區管理費", "2026-03-15", Decimal("12000"), counterparty_account="700:00000*****1111"),
        RecurringEvent("PY", "sc_transfer_tx", "社區管理費", "2026-06-15", Decimal("12000"), counterparty_account="700:00000*****1111"),
        RecurringEvent("PY", "sc_transfer_tx", "社區管理費", "2026-09-15", Decimal("12000"), counterparty_account="700:00000*****1111"),
        # 4. Annual insurance (single observed annual policy)
        RecurringEvent("PY", "taishin_cc_stmt", "示範人壽保險股份有限公司", "2026-04-12", Decimal("24000")),
        # 5. Monthly subscription (3 cycles, fixed $479)
        RecurringEvent("Kigo", "sinopac_cc_stmt", "GOOGLE *YouTubePremium SINGAPORE SG", "2026-08-18", Decimal("479")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "GOOGLE *YouTubePremium SINGAPORE SG", "2026-09-18", Decimal("479")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "GOOGLE *YouTubePremium SINGAPORE SG", "2026-10-18", Decimal("479")),
        # 6. Fixed installment (tax 12-month plan + SinoPac dash installment across multiple months)
        RecurringEvent("Kigo", "taishin_cc_stmt", "114年度綜所稅款 第06/12期 /TW", "2026-11-11", Decimal("50000"), installment="06/12"),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "6- 1 期 : 示範百貨", "2026-08-21", Decimal("1000"), installment="1/6"),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "6- 2 期 : 示範百貨", "2026-09-21", Decimal("1000"), installment="2/6"),
        # 7. Housing transfer with mixed ● / * masking merges into same stream; one-off lump sum excluded
        RecurringEvent("PY", "sc_transfer_tx", "示範房子轉帳", "2026-09-02", Decimal("50000"), counterparty_account="807:20000●●●●●1234"),
        RecurringEvent("PY", "sc_transfer_tx", "示範房子轉帳", "2026-10-02", Decimal("50000"), counterparty_account="807:20000*****1234"),
        RecurringEvent("Kigo", "public_db", "房貸一次性整筆", "2026-01-11", Decimal("500000")),
    ]

    bills = detect_recurring_bills(events, as_of_date=date(2026, 12, 13))
    by_name = {b.name: b for b in bills}

    # Housing transfer isolated into housing_transfer group (mixed ●/* merged; one-off 500k excluded)
    housing_list = [b for b in bills if b.bill_group == "housing_transfer"]
    assert len(housing_list) == 2
    housing_kigo = next(b for b in housing_list if b.owner == "Kigo")
    assert housing_kigo.cadence == "monthly"
    assert housing_kigo.expected_amount == Decimal("45000")
    assert housing_kigo.observed_count == 4
    assert housing_kigo.next_expected_date == "2026-12-10"
    housing_py = next(b for b in housing_list if b.owner == "PY")
    assert housing_py.observed_count == 2
    assert housing_py.expected_amount == Decimal("50000")

    # Bi-monthly electricity
    elec = next(b for b in bills if "台電" in b.name)
    assert elec.bill_group == "living"
    assert elec.cadence == "bimonthly"
    assert elec.expected_amount == Decimal("3600")
    assert elec.next_expected_date == "2026-11-30"

    # Quarterly HOA
    hoa = next(b for b in bills if "管理費" in b.name)
    assert hoa.bill_group == "living"
    assert hoa.cadence == "quarterly"
    assert hoa.expected_amount == Decimal("12000")
    assert hoa.next_expected_date == "2026-12-15"

    # Annual insurance
    ins = next(b for b in bills if "示範人壽保險" in b.name)
    assert ins.bill_group == "living"
    assert ins.cadence == "annual"
    assert ins.expected_amount == Decimal("24000")
    assert ins.next_expected_date == "2027-04-12"

    # Monthly subscription
    yt = by_name["YouTube Premium"]
    assert yt.cadence == "monthly"
    assert yt.expected_amount == Decimal("479")

    # Installment plans: tax 12m + SinoPac 6m merged into single bill
    insts = [b for b in bills if b.bill_group == "installment"]
    assert len(insts) == 2
    tax = next(b for b in insts if "綜所稅" in b.name)
    assert tax.cadence == "monthly"
    assert tax.expected_amount == Decimal("50000")
    assert tax.end_date is not None and tax.end_date.startswith("2027-05")
    dept = next(b for b in insts if "示範百貨" in b.name)
    assert dept.observed_count == 2


def test_rejects_variable_retail_food_delivery_fx_fees_and_plain_own_transfers():
    events = [
        # Food delivery noise (4 times, ~30d apart, variable amounts)
        RecurringEvent("Kigo", "sinopac_cc_stmt", "優步－示範便當店", "2026-07-05", Decimal("280")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "優步－示範便當店", "2026-08-05", Decimal("450")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "優步－示範便當店", "2026-09-05", Decimal("310")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "優步－示範便當店", "2026-10-05", Decimal("520")),
        # Supermarket retail noise
        RecurringEvent("Kigo", "sinopac_cc_stmt", "全支付－全聯實業", "2026-07-10", Decimal("400")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "全支付－全聯實業", "2026-08-10", Decimal("1800")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "全支付－全聯實業", "2026-09-10", Decimal("650")),
        # Plain own-account cash shuffling (not mortgage/house)
        RecurringEvent("Kigo", "sc_transfer_tx", "台新", "2026-08-29", Decimal("100000"), counterparty_name="王○明"),
        RecurringEvent("Kigo", "sc_transfer_tx", "台新", "2026-09-29", Decimal("120000"), counterparty_name="王○明"),
        RecurringEvent("Kigo", "sc_transfer_tx", "台新", "2026-10-29", Decimal("170000"), counterparty_name="王○明"),
        # Foreign transaction fee noise
        RecurringEvent("Kigo", "sinopac_cc_stmt", "TESTSHOP 國外交易服務費", "2026-08-18", Decimal("7")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "TESTSHOP 國外交易服務費", "2026-09-18", Decimal("7")),
        RecurringEvent("Kigo", "sinopac_cc_stmt", "TESTSHOP 國外交易服務費", "2026-10-18", Decimal("7")),
    ]
    bills = detect_recurring_bills(events, as_of_date=date(2026, 12, 13))
    assert bills == []


def test_merge_preserves_user_status_and_edits_while_refreshing_telemetry():
    detected = [
        DetectedBill(
            fingerprint="v1:fixed:Kigo:yt",
            name="YouTube Premium",
            owner="Kigo",
            bill_group="living",
            cadence="monthly",
            expected_amount=Decimal("479"),
            amount_min=Decimal("479"),
            amount_max=Decimal("479"),
            amount_cv=0.0,
            payment_method="永豐信用卡",
            anchor_day=18,
            observed_count=5,
            median_gap_days=30.5,
            first_seen_date="2026-07-18",
            last_seen_date="2026-11-18",
            next_expected_date="2026-12-18",
        ),
        DetectedBill(
            fingerprint="v1:fixed:Kigo:ignored_item",
            name="已忽略項目",
            owner="Kigo",
            bill_group="living",
            cadence="monthly",
            expected_amount=Decimal("300"),
            amount_min=Decimal("300"),
            amount_max=Decimal("300"),
            amount_cv=0.0,
            payment_method="台新信用卡",
            anchor_day=5,
            observed_count=4,
            median_gap_days=30.0,
            first_seen_date="2026-08-05",
            last_seen_date="2026-11-05",
            next_expected_date="2026-12-05",
        ),
        DetectedBill(
            fingerprint="v1:fixed:PY:new_bill",
            name="新偵測帳單",
            owner="PY",
            bill_group="living",
            cadence="quarterly",
            expected_amount=Decimal("12000"),
            amount_min=Decimal("12000"),
            amount_max=Decimal("12000"),
            amount_cv=0.0,
            payment_method="渣打轉帳",
            anchor_day=15,
            observed_count=3,
            median_gap_days=91.0,
            first_seen_date="2026-03-15",
            last_seen_date="2026-09-15",
            next_expected_date="2026-12-15",
        ),
    ]
    existing = [
        {
            "fingerprint": "v1:fixed:Kigo:yt",
            "status": "confirmed",
            "name": "家庭 YouTube Premium",
            "expected_amount": 499,
            "cadence": "monthly",
            "bill_group": "living",
            "metadata": {"user_edited": True},
        },
        {
            "fingerprint": "v1:fixed:Kigo:ignored_item",
            "status": "dismissed",
            "name": "已忽略項目",
            "expected_amount": 300,
            "cadence": "monthly",
            "bill_group": "living",
            "metadata": {},
        },
    ]

    payloads = merge_detected_with_existing(detected, existing)
    by_fp = {p["fingerprint"]: p for p in payloads}

    # Confirmed & user-edited bill keeps user's status, name, and amount while refreshing last_seen_date/observed_count
    assert by_fp["v1:fixed:Kigo:yt"]["status"] == "confirmed"
    assert by_fp["v1:fixed:Kigo:yt"]["name"] == "家庭 YouTube Premium"
    assert by_fp["v1:fixed:Kigo:yt"]["expected_amount"] == 499.0
    assert by_fp["v1:fixed:Kigo:yt"]["last_seen_date"] == "2026-11-18"
    assert by_fp["v1:fixed:Kigo:yt"]["observed_count"] == 5

    # Dismissed bill stays dismissed (never resurrected as candidate)
    assert by_fp["v1:fixed:Kigo:ignored_item"]["status"] == "dismissed"

    # Brand new bill enters as candidate
    assert by_fp["v1:fixed:PY:new_bill"]["status"] == "candidate"


def test_compute_next_expected_date_clamps_month_end():
    assert compute_next_expected_date("2026-01-31", "monthly") == "2026-02-28"
    assert compute_next_expected_date("2026-08-31", "bimonthly") == "2026-10-31"
    assert compute_next_expected_date("2026-11-30", "quarterly") == "2027-02-28"
    assert compute_next_expected_date("2026-04-12", "annual") == "2027-04-12"


def test_cli_detect_recurring_dry_run_and_upsert():
    from unittest.mock import MagicMock, patch
    from finance_ingest import cli
    from finance_ingest.config import AccountsConfig, OwnerConfig, RulesConfig

    accounts = AccountsConfig(
        owners={
            "Kigo": OwnerConfig(owner="Kigo", gws_config_dir="~/.config/gws-kigo", local_inbox_dir=""),
            "PY": OwnerConfig(owner="PY", gws_config_dir="~/.config/gws-py", local_inbox_dir=""),
        }
    )
    fake_repo = MagicMock()
    fake_repo._get_all.return_value = [
        {"date": "2026-08-18", "store_name": "GOOGLE *YouTubePremium", "amount": 479, "paid_by": "Kigo", "category_id": None, "is_dismissed": False, "metadata": {"parser_id": "sinopac_cc_stmt"}},
        {"date": "2026-09-18", "store_name": "GOOGLE *YouTubePremium", "amount": 479, "paid_by": "Kigo", "category_id": None, "is_dismissed": False, "metadata": {"parser_id": "sinopac_cc_stmt"}},
        {"date": "2026-10-18", "store_name": "GOOGLE *YouTubePremium", "amount": 479, "paid_by": "Kigo", "category_id": None, "is_dismissed": False, "metadata": {"parser_id": "sinopac_cc_stmt"}},
    ]
    fake_repo.get_recurring_bills.return_value = []
    fake_repo.upsert_recurring_bills.return_value = 1

    with (
        patch("finance_ingest.cli._load_configs", return_value=(accounts, RulesConfig())),
        patch("finance_ingest.cli._make_repo", return_value=fake_repo),
    ):
        rc_dry = cli.main(["detect-recurring", "--schema", "dev", "--dry-run"])
        assert rc_dry == 0
        fake_repo.upsert_recurring_bills.assert_not_called()

        rc_live = cli.main(["detect-recurring", "--schema", "dev"])
        assert rc_live == 0
        fake_repo.upsert_recurring_bills.assert_called_once()
        upserted_payload = fake_repo.upsert_recurring_bills.call_args.args[0]
        assert len(upserted_payload) == 1
        assert upserted_payload[0]["name"] == "YouTube Premium"
        assert upserted_payload[0]["status"] == "candidate"


def test_aggregates_transfers_by_counterparty_account_across_owners_and_sums_monthly():
    events = [
        # 1. Shared mortgage account paid by BOTH Kigo & PY in the same month (masked SC + unmasked DAWHO + unseparated DAWHO)
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸", "2026-01-10", Decimal("46000"), counterparty_account="822:00000*****1111"),
        RecurringEvent("PY", "sinopac_dawho_tx", "轉中信", "2026-01-15", Decimal("46000"), counterparty_account="822:00000999991111"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸", "2026-02-10", Decimal("46000"), counterparty_account="822:00000*****1111"),
        RecurringEvent("PY", "sinopac_dawho_tx", "房貸", "2026-02-14", Decimal("46000"), counterparty_account="82200000999991111"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範房貸", "2026-03-10", Decimal("46000"), counterparty_account="822:00000*****1111"),
        RecurringEvent("PY", "sc_transfer_tx", "轉中信房貸", "2026-03-14", Decimal("40000"), counterparty_account="822:00000*****1111"),
        # 2. Tuition account paid across two tranches in May and across different memos/owners
        RecurringEvent("Kigo", "sc_transfer_tx", "示範學費", "2026-04-02", Decimal("16000"), counterparty_account="007:00000*****2222"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範幼兒園名", "2026-05-04", Decimal("16000"), counterparty_account="007:00000*****2222"),
        RecurringEvent("PY", "sinopac_dawho_tx", "示範學費", "2026-05-25", Decimal("16000"), counterparty_account="00700000999992222"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範學費", "2026-06-05", Decimal("32000"), counterparty_account="007:00000*****2222"),
        # 3. Credit card funding / payoff account -> MUST be excluded (already counted via CC statements)
        RecurringEvent("Kigo", "sc_transfer_tx", "台新卡費", "2026-08-20", Decimal("25000"), counterparty_account="812:00000*****3333"),
        RecurringEvent("Kigo", "sc_transfer_tx", "台新卡費", "2026-08-20", Decimal("25000"), counterparty_account="812:00000*****3333"),
        RecurringEvent("PY", "sinopac_dawho_tx", "台新", "2026-09-22", Decimal("50000"), counterparty_account="81200000999993333"),
        # 4. One-off renovation/downpayment account -> MUST still be excluded
        RecurringEvent("PY", "sinopac_dawho_tx", "房子頭期1", "2026-05-01", Decimal("300000"), counterparty_account="005:00000*****4444"),
        RecurringEvent("PY", "sinopac_dawho_tx", "房子頭期2", "2026-06-01", Decimal("300000"), counterparty_account="005:00000*****4444"),
        # 5. Same-day identical-amount split tranches on a tuition/living account -> BOTH summed in monthly total
        RecurringEvent("Kigo", "sc_transfer_tx", "示範托嬰費", "2026-07-05", Decimal("10000"), counterparty_account="013:00000*****5555"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範托嬰費", "2026-07-05", Decimal("10000"), counterparty_account="013:00000*****5555"),
        RecurringEvent("Kigo", "sc_transfer_tx", "示範托嬰費", "2026-08-05", Decimal("20000"), counterparty_account="013:00000*****5555"),
    ]

    bills = detect_recurring_bills(events, as_of_date=date(2026, 12, 13))

    # Mortgage: merged into 1 single Both housing_transfer bill with monthly summed median = 92,000 and NO unmasked digits persisted
    housing = [b for b in bills if b.bill_group == "housing_transfer"]
    assert len(housing) == 1
    assert housing[0].owner == "Both"
    assert housing[0].observed_count == 3
    assert housing[0].expected_amount == Decimal("92000")
    assert housing[0].metadata["counterparty_account"] == "822:*1111"
    assert "99999" not in str(housing[0].metadata.get("canonical_key", ""))
    assert housing[0].metadata["payers"] == ["Kigo", "PY"]
    assert len(housing[0].metadata["monthly_breakdown"]) == 3
    assert housing[0].metadata["ytd_year"] == 2026
    assert housing[0].metadata["ytd_total"] == 270000.0
    assert housing[0].metadata["ytd_count"] == 6

    # Tuition: merged into 1 single Both living bill across memos & tranches (Apr=16k, May=32k, Jun=32k -> median 32k)
    tuition = [b for b in bills if b.bill_group == "living" and b.metadata.get("counterparty_account") == "007:*2222"]
    assert len(tuition) == 1
    assert tuition[0].owner == "Both"
    assert tuition[0].observed_count == 3
    assert tuition[0].expected_amount == Decimal("32000")
    assert tuition[0].metadata["payers"] == ["Kigo", "PY"]
    assert tuition[0].metadata["ytd_total"] == 80000.0

    # Same-day identical-amount split tranches (10k + 10k = 20k in Jul, 20k in Aug -> median 20k)
    split_day = [b for b in bills if b.bill_group == "living" and b.metadata.get("counterparty_account") == "013:*5555"]
    assert len(split_day) == 1
    assert split_day[0].observed_count == 2
    assert split_day[0].expected_amount == Decimal("20000")

    # Credit card funding/payoff account MUST be completely excluded (no double-counting with CC statements)
    assert not any(b.bill_group == "card_funding" for b in bills)
    assert not any(b.metadata.get("counterparty_account") == "812:*3333" for b in bills)

    # Downpayment account excluded
    assert not any(b.metadata.get("counterparty_account") == "005:*4444" for b in bills)
