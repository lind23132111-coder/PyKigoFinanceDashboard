"""CLI entrypoint for finance-ingest (setup-keychain / audit-gmail / run / status / replay)."""

from __future__ import annotations

import argparse
import calendar
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import zipfile
from dotenv import load_dotenv

from finance_ingest.auto_lock import (
    build_seed_rules,
    classify_and_evaluate_auto_lock,
    detect_auto_learned_rules,
)
from finance_ingest.classifier import classify_transactions
from finance_ingest.config import (
    AccountsConfig,
    OwnerConfig,
    RulesConfig,
    load_accounts_config,
    load_rules_config,
)
from finance_ingest.gws_client import GwsAuthError, GwsGmailClient
from finance_ingest.health import (
    AlreadyRunningError,
    acquire_nonblocking_lock,
    notify_macos,
    read_health,
    write_health,
)
from finance_ingest.keychain import (
    InvalidPdfPasswordError,
    KeychainLockedError,
    KeychainNotFoundError,
    extract_pdf_text_in_memory,
    get_secret,
    set_secret,
)
from finance_ingest.parsers.base import StatementResult
from finance_ingest.parsers.cathay import parse_cathay_cc_stmt_text
from finance_ingest.parsers.ctbc import (
    generate_recurring_mortgage_transactions,
    parse_ctbc_mortgage_event_html,
)
from finance_ingest.parsers.dbs import parse_dbs_cc_stmt_text
from finance_ingest.parsers.fubon import is_fubon_cc_pdf_text, parse_fubon_cc_stmt_text
from finance_ingest.parsers.hsbc import (
    is_hsbc_cc_pdf_text,
    parse_hsbc_cc_instant_html,
    parse_hsbc_cc_local_text,
    parse_hsbc_cc_stmt_pdf_bytes,
    parse_hsbc_stmt_text,
)
from finance_ingest.parsers.landbank import parse_landbank_bank_stmt_text
from finance_ingest.parsers.mof_einvoice import parse_mof_einvoice_bytes
from finance_ingest.parsers.sc import (
    parse_sc_bank_stmt_text,
    parse_sc_cc_stmt_text,
    parse_sc_transfer_tx_html,
)
from finance_ingest.parsers.sinopac import (
    parse_sinopac_autodebit_html,
    parse_sinopac_bank_stmt_text,
    parse_sinopac_cc_instant_html,
    parse_sinopac_cc_stmt_text,
    parse_sinopac_dawho_tx_html,
)
from finance_ingest.parsers.taishin import (
    parse_richart_xls_bytes,
    parse_taishin_bank_stmt_text,
    parse_taishin_cc_stmt_text,
)
from finance_ingest.reconciler import ExistingExpense, reconcile_source, sort_sources_for_processing
from finance_ingest.router import route_gmail_message
from finance_ingest.supabase_repo import SupabaseRepo
from finance_ingest.transfer_filter import filter_non_expenses, partition_transactions

REPO_ROOT = Path(__file__).resolve().parents[3]
INGEST_ROOT = REPO_ROOT / "ingest"
DEFAULT_ACCOUNTS_PATH = INGEST_ROOT / "config" / "accounts.yaml"
FALLBACK_ACCOUNTS_PATH = INGEST_ROOT / "config" / "accounts.example.yaml"
DEFAULT_RULES_PATH = INGEST_ROOT / "config" / "rules.yaml"
DEFAULT_CUTOVER_DATE = "2026-04-01"

GMAIL_KEYWORDS = (
    "電子帳單 OR 對帳單 OR 月結單 OR 信用卡帳單 OR 消費通知 OR 刷卡通知 OR 轉帳通知 "
    "OR DAWHO OR 台幣存款轉帳 OR 台幣轉帳預約 OR 發票彙整 "
    "OR 交易明細 OR 帳務明細 OR 代扣繳 OR 火險 OR 地震險 OR 房貸 OR 利率"
)
GMAIL_CANDIDATE_QUERY_TEMPLATE = f"({GMAIL_KEYWORDS}) after:{{since_slash}}"

SKIP_DONE_STATUSES = {
    "processed",
    "skipped_excluded",
    "skipped_transfer",
    "skipped_duplicate",
    "notified_reminder",
}
RETRYABLE_FAILED_STATUSES = {"failed", "needs_password", "checksum_mismatch"}

SUPPORTED_GMAIL_PARSERS = {
    "mof_einvoice",
    "sinopac_cc_instant",
    "sinopac_cc_stmt",
    "sinopac_dawho_tx",
    "sinopac_bank_stmt",
    "sinopac_autodebit",
    "hsbc_cc_instant",
    "hsbc_cc_stmt",
    "hsbc_stmt",
    "taishin_cc_stmt",
    "taishin_bank_stmt",
    "taishin_richart_xls",
    "sc_bank_stmt",
    "sc_cc_stmt",
    "sc_transfer_tx",
    "dbs_cc_stmt",
    "cathay_cc_stmt",
    "landbank_bank_stmt",
    "ctbc_mortgage",
}

PARSER_PASSWORD_ROLE = {
    "sinopac_cc_stmt": "id_upper",
    "sinopac_bank_stmt": "id_upper",
    "hsbc_cc_stmt": "id_upper",
    "hsbc_stmt": "hsbc_stmt",
    "taishin_cc_stmt": "taishin_cc",
    "taishin_bank_stmt": "id_upper",
    "taishin_richart_xls": "id_upper",
    "sc_bank_stmt": "id_upper",
    "sc_cc_stmt": "id_upper",
    "dbs_cc_stmt": "dbs_cc",
    "cathay_cc_stmt": "id_upper",
    "landbank_bank_stmt": "id_upper",
}

PARSER_SOURCE_TYPE = {
    "sinopac_cc_instant": "cc_instant",
    "hsbc_cc_instant": "cc_instant",
    "sinopac_dawho_tx": "bank_tx",
    "sc_transfer_tx": "bank_tx",
    "sinopac_autodebit": "bank_tx",
    "ctbc_mortgage": "recurring",
    "sinopac_cc_stmt": "cc_stmt",
    "taishin_cc_stmt": "cc_stmt",
    "hsbc_stmt": "cc_stmt",
    "hsbc_cc_stmt": "cc_stmt",
    "dbs_cc_stmt": "cc_stmt",
    "cathay_cc_stmt": "cc_stmt",
    "sc_cc_stmt": "cc_stmt",
    "fubon_cc_local": "cc_stmt",
    "hsbc_cc_local": "cc_stmt",
    "sinopac_bank_stmt": "bank_stmt",
    "sc_bank_stmt": "bank_stmt",
    "taishin_bank_stmt": "bank_stmt",
    "taishin_richart_xls": "bank_stmt",
    "landbank_bank_stmt": "bank_stmt",
    "mof_einvoice": "mof_einvoice",
}


def _today() -> date:
    return date.today()


def _resolve_reminder_parser_id(sender: str, subject: str) -> str:
    s_from = (sender or "").lower()
    _ = subject or ""
    if "taipeifubon.com.tw" in s_from:
        return "fubon_cc_local"
    if "cathaybk.com.tw" in s_from:
        return "cathay_bank_stmt"
    if "ctbcbank.com" in s_from:
        return "ctbc_mortgage"
    return "notified_reminder"


def _load_configs() -> tuple[AccountsConfig, RulesConfig]:
    load_dotenv(REPO_ROOT / ".env.local")
    acc_path = DEFAULT_ACCOUNTS_PATH if DEFAULT_ACCOUNTS_PATH.exists() else FALLBACK_ACCOUNTS_PATH
    return load_accounts_config(acc_path), load_rules_config(DEFAULT_RULES_PATH)


def _select_owners(accounts: AccountsConfig, owner_arg: str) -> list[OwnerConfig]:
    if owner_arg.lower() == "all":
        return list(accounts.owners.values())
    for k, v in accounts.owners.items():
        if k.lower() == owner_arg.lower():
            return [v]
    raise SystemExit(f"Unknown owner '{owner_arg}'. Expected one of: all, {', '.join(accounts.owners)}")


def _make_repo(schema: str) -> SupabaseRepo:
    url = get_secret("supabase_url", env_fallback="NEXT_PUBLIC_SUPABASE_URL")
    key = get_secret("supabase_service_role_key", env_fallback="SUPABASE_SERVICE_ROLE_KEY")
    return SupabaseRepo(url=url, service_role_key=key, schema=schema)


def derive_bank_passwords(national_id: str, birthday_yyyymmdd: str) -> dict[str, str]:
    """Derive Taiwan bank PDF statement passwords from National ID + YYYYMMDD birthday.

    Verified from real bank statement cover emails:
      - id_upper   : National ID uppercase (SinoPac CC/Bank, Taishin Bank, SC CC/Bank, Cathay CC, Landbank)
      - taishin_cc : ID last 2 digits + MMDD
      - dbs_cc     : ID last 4 digits + MMDD
      - hsbc_stmt  : DDMMYY + ID first 6 chars (uppercase letter + 5 digits)
    """
    nid = national_id.strip().upper()
    bday = re.sub(r"\D+", "", birthday_yyyymmdd.strip())
    if not re.fullmatch(r"[A-Z][0-9]{9}", nid):
        raise ValueError("Invalid Taiwan National ID format (expected 1 uppercase letter + 9 digits)")
    if not re.fullmatch(r"\d{8}", bday):
        raise ValueError("Invalid birthday format (expected YYYYMMDD)")
    # Validate calendar date
    date(int(bday[:4]), int(bday[4:6]), int(bday[6:8]))
    mmdd = bday[4:8]
    ddmmyy = bday[6:8] + bday[4:6] + bday[2:4]
    return {
        "id_upper": nid,
        "taishin_cc": f"{nid[-2:]}{mmdd}",
        "dbs_cc": f"{nid[-4:]}{mmdd}",
        "hsbc_stmt": f"{ddmmyy}{nid[:6]}",
    }


def cmd_setup_keychain(args: argparse.Namespace) -> int:
    load_dotenv(REPO_ROOT / ".env.local")
    key_map = {
        "system": ["supabase_url", "supabase_service_role_key", "gemini_api_key"],
        "kigo": ["kigo_id_upper", "kigo_taishin_cc", "kigo_dbs_cc", "kigo_hsbc_stmt"],
        "py": ["py_id_upper", "py_taishin_cc", "py_hsbc_stmt"],
    }
    env_imports = {
        "supabase_url": "NEXT_PUBLIC_SUPABASE_URL",
        "supabase_service_role_key": "SUPABASE_SERVICE_ROLE_KEY",
        "gemini_api_key": "GEMINI_API_KEY",
    }
    owner_arg = args.owner.lower()
    sections = ["system", "kigo", "py"] if owner_arg == "all" else [owner_arg]
    manual_mode = bool(getattr(args, "manual", False))

    for section in sections:
        print(f"\nConfiguring macOS Keychain keys for '{section}' (leave blank to skip):")
        if section == "system" or manual_mode:
            for k in key_map[section]:
                env_name = env_imports.get(k)
                env_val = os.getenv(env_name, "").strip() if env_name else ""
                if env_val and not manual_mode:
                    set_secret(k, env_val)
                    print(f"  {k}: auto-imported from .env.local ({env_name})")
                    continue
                val = getpass.getpass(f"  {k}: ").strip()
                if val:
                    set_secret(k, val)
                    print(f"    saved '{k}' to Keychain.")
        else:
            nid = getpass.getpass(f"  {section} 身分證字號 (10碼, 隱藏輸入): ").strip()
            if not nid:
                print(f"  skipped '{section}'.")
                continue
            bday = getpass.getpass(f"  {section} 西元生日 (YYYYMMDD, 隱藏輸入): ").strip()
            if not bday:
                print(f"  skipped '{section}' (birthday required to derive bank PDF passwords).")
                continue
            try:
                derived = derive_bank_passwords(nid, bday)
            except ValueError as exc:
                print(f"  ERROR for '{section}': {exc}")
                return 2
            role_to_key = {
                "id_upper": f"{section}_id_upper",
                "taishin_cc": f"{section}_taishin_cc",
                "dbs_cc": f"{section}_dbs_cc",
                "hsbc_stmt": f"{section}_hsbc_stmt",
            }
            for role, kc_key in role_to_key.items():
                if kc_key in key_map[section]:
                    set_secret(kc_key, derived[role])
                    print(f"    derived & saved '{kc_key}' to Keychain.")
    return 0


def cmd_audit_gmail(args: argparse.Namespace) -> int:
    accounts, _ = _load_configs()
    owners = _select_owners(accounts, args.owner)
    for cfg in owners:
        client = GwsGmailClient(cfg.gws_config_dir)
        email = client.probe_profile()
        print(f"\n=== Audit {cfg.owner} ({email}) — last {args.days} days ===")
        mids = client.list_message_ids(
            f"({GMAIL_KEYWORDS}) newer_than:{args.days}d",
            max_results=120,
        )
        by_route: dict[str, int] = defaultdict(int)
        for mid in mids:
            md = client.get_metadata(mid)
            route = route_gmail_message(md.sender, md.subject, [])
            by_route[route] += 1
        for route, count in sorted(by_route.items(), key=lambda kv: -kv[1]):
            print(f"  {route:22s}: {count}")
    return 0


def _parse_gmail_item(
    *,
    parser_id: str,
    owner_cfg: OwnerConfig,
    html_body: str,
    attachment_bytes: bytes | None,
) -> StatementResult:
    owner_lit: Any = owner_cfg.owner
    if parser_id == "sinopac_cc_instant":
        return parse_sinopac_cc_instant_html(html_body, owner=owner_lit)
    if parser_id == "sinopac_dawho_tx":
        return parse_sinopac_dawho_tx_html(html_body, owner=owner_lit)
    if parser_id == "sinopac_autodebit":
        return parse_sinopac_autodebit_html(html_body, owner=owner_lit)
    if parser_id == "hsbc_cc_instant":
        return parse_hsbc_cc_instant_html(html_body, owner=owner_lit)
    if parser_id == "sc_transfer_tx":
        return parse_sc_transfer_tx_html(html_body, owner=owner_lit)
    if parser_id == "ctbc_mortgage":
        return parse_ctbc_mortgage_event_html(html_body, owner=owner_lit)
    if parser_id == "mof_einvoice":
        if not attachment_bytes:
            raise ValueError("MOF e-invoice email missing attachment")
        return parse_mof_einvoice_bytes(attachment_bytes, owner=owner_lit)

    if parser_id == "taishin_richart_xls":
        if not attachment_bytes:
            raise ValueError("taishin_richart_xls email missing attachment")
        role = PARSER_PASSWORD_ROLE.get(parser_id)
        pwd_richart: str | None = None
        if role:
            kc_key = owner_cfg.keychain_keys.get(role)
            if not kc_key:
                raise KeychainNotFoundError(f"No keychain key mapping for {owner_cfg.owner}.{role}")
            pwd_richart = get_secret(kc_key)
        xls_bytes = attachment_bytes
        if zipfile.is_zipfile(io.BytesIO(attachment_bytes)):
            with zipfile.ZipFile(io.BytesIO(attachment_bytes)) as zf:
                xls_member = next((n for n in zf.namelist() if n.lower().endswith(".xls")), None)
                if not xls_member:
                    raise ValueError("Richart zip missing .xls entry")
                try:
                    xls_bytes = zf.read(xls_member, pwd=(pwd_richart.encode("utf-8") if pwd_richart else None))
                except RuntimeError as exc:
                    raise InvalidPdfPasswordError(f"Failed to decrypt Richart zip: {exc}") from exc
        return parse_richart_xls_bytes(xls_bytes, owner=owner_lit)

    if not attachment_bytes:
        raise ValueError(f"{parser_id} email missing PDF attachment")
    role = PARSER_PASSWORD_ROLE.get(parser_id)
    pwd: str | None = None
    if role:
        kc_key = owner_cfg.keychain_keys.get(role)
        if not kc_key:
            raise KeychainNotFoundError(f"No keychain key mapping for {owner_cfg.owner}.{role}")
        pwd = get_secret(kc_key)
    if parser_id == "hsbc_cc_stmt":
        return parse_hsbc_cc_stmt_pdf_bytes(attachment_bytes, password=pwd, owner=owner_lit)
    pdf_text = extract_pdf_text_in_memory(attachment_bytes, password=pwd)

    if parser_id == "sinopac_cc_stmt":
        return parse_sinopac_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "sinopac_bank_stmt":
        return parse_sinopac_bank_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "hsbc_stmt":
        return parse_hsbc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "taishin_cc_stmt":
        return parse_taishin_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "taishin_bank_stmt":
        return parse_taishin_bank_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "sc_bank_stmt":
        return parse_sc_bank_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "sc_cc_stmt":
        return parse_sc_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "dbs_cc_stmt":
        return parse_dbs_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "cathay_cc_stmt":
        return parse_cathay_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "landbank_bank_stmt":
        return parse_landbank_bank_stmt_text(pdf_text, owner=owner_lit)
    raise ValueError(f"Unsupported parser: {parser_id}")


def _ingest_parsed_result(
    *,
    parsed: StatementResult,
    src_base: dict[str, Any],
    period_or_ext: str,
    label: str,
    owner_cfg: OwnerConfig,
    accounts: AccountsConfig,
    rules: RulesConfig,
    repo: SupabaseRepo,
    existing: list[ExistingExpense],
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    recent_reviewed: list[dict[str, Any]],
    use_llm: bool,
    gemini_key: str | None,
    dry_run: bool,
    allow_checksum_mismatch: bool,
    health: dict[str, Any],
    skipped_transfer_refs: dict[tuple[str, str, int], int] | None = None,
    db_rules: list[dict[str, Any]] | None = None,
    confirmed_recurring: list[dict[str, Any]] | None = None,
    cutover_date: str | None = DEFAULT_CUTOVER_DATE,
) -> tuple[str, bool, bool, list[ExistingExpense]]:
    """Run checksum -> transfer filter -> reconcile -> classify -> DB atomic RPC for one parsed source."""
    parser_id = parsed.parser_id
    if parsed.checksum_ok is False and not allow_checksum_mismatch:
        health["failures"].append({"owner": owner_cfg.owner, "parser_id": parser_id, "error": "checksum_mismatch"})
        if not dry_run:
            repo.ingest_source_batch(
                {
                    **src_base,
                    "status": "checksum_mismatch",
                    "parsed_count": len(parsed.transactions),
                    "checksum_ok": False,
                    "checksum_details": [c.to_dict() for c in parsed.checksums],
                    "error_message": "Statement total checksum mismatch",
                },
                [],
                [],
            )
            notify_macos("Finance Ingest Checksum 異常", f"{owner_cfg.owner} {parser_id} 帳單總額驗算不符")
        return "checksum_mismatch", True, False, existing

    kept, skipped, couple_settlements = partition_transactions(
        parsed.transactions,
        accounts,
        owner=owner_cfg.owner,
    )

    # Enforce automation cutover date (default 2026-04-01; pre-cutover ledger was manually reconciled)
    cutover_skipped: list[Any] = []
    if cutover_date:
        post_cutover = []
        for tx in kept:
            if tx.date < cutover_date:
                cutover_skipped.append(tx)
            else:
                post_cutover.append(tx)
        kept = post_cutover

        post_cutover_settlements = []
        for tx, reason, partner in couple_settlements:
            if tx.date < cutover_date:
                cutover_skipped.append(tx)
            else:
                post_cutover_settlements.append((tx, reason, partner))
        couple_settlements = post_cutover_settlements

    # Record verified couple-to-couple transfers directly into settlements (idempotent + ±2d manual dedup)
    settlements_inserted = 0
    if couple_settlements:
        existing_settlements = (
            repo.get_existing_settlements()
            if hasattr(repo, "get_existing_settlements")
            else []
        )
        if not isinstance(existing_settlements, list):
            existing_settlements = []
        seen_fps: set[str] = {
            str(s.get("source_fingerprint"))
            for s in existing_settlements
            if isinstance(s, dict) and s.get("source_fingerprint")
        }
        settle_seq: dict[tuple[str, str, str, int], int] = defaultdict(int)
        for tx, _reason, partner in couple_settlements:
            amt_cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
            seq_key = (owner_cfg.owner, partner, tx.date, amt_cents)
            seq_idx = settle_seq[seq_key]
            settle_seq[seq_key] += 1
            fp = f"v1:settlement:{owner_cfg.owner}->{partner}:{tx.date}:{amt_cents}:{seq_idx}"
            if fp in seen_fps:
                continue

            # Check ±2 day manual settlement dedup (same payer, payee, amount, no source_fingerprint)
            tx_dt = date.fromisoformat(tx.date)
            matched_manual = False
            for ex in existing_settlements:
                if not isinstance(ex, dict) or ex.get("source_fingerprint"):
                    continue
                if str(ex.get("payer") or "").upper() != owner_cfg.owner.upper():
                    continue
                if str(ex.get("payee") or "").upper() != partner.upper():
                    continue
                try:
                    ex_amt = Decimal(str(ex.get("amount") or "0"))
                    ex_dt = date.fromisoformat(str(ex.get("settlement_date") or "")[:10])
                except Exception:
                    continue
                if abs(ex_amt - tx.amount) <= Decimal("1") and abs((tx_dt - ex_dt).days) <= 2:
                    matched_manual = True
                    break
            if matched_manual:
                continue

            note_parts = [p for p in (tx.bank, tx.store_name) if p]
            settle_payload = {
                "settlement_date": tx.date,
                "amount": float(tx.amount),
                "payer": owner_cfg.owner,
                "payee": partner,
                "project_label": "all",
                "goal_id": None,
                "notes": f"自動偵測夫妻互轉：{' '.join(note_parts)}"[:160],
                "source_fingerprint": fp,
            }
            if dry_run:
                print(
                    f"[DRY-RUN SETTLEMENT] {owner_cfg.owner}->{partner} {tx.date} "
                    f"NT${tx.amount} ({tx.store_name})"
                )
            elif hasattr(repo, "upsert_couple_settlement"):
                if repo.upsert_couple_settlement(settle_payload):
                    settlements_inserted += 1
                    seen_fps.add(fp)
                    health["settlements_inserted"] = int(health.get("settlements_inserted", 0)) + 1

    # For SC /Type3 PDF (which lacks CJK counterparty text), suppress rows already filtered via sc_transfer_tx
    if parser_id == "sc_bank_stmt" and skipped_transfer_refs:
        still_kept = []
        for tx in kept:
            cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
            key = (tx.bank or "渣打銀行", tx.date, cents)
            if skipped_transfer_refs.get(key, 0) > 0:
                skipped_transfer_refs[key] -= 1
                skipped.append((tx, "matched_skipped_bank_tx"))
            else:
                still_kept.append(tx)
        kept = still_kept

    # Record filtered bank_tx transfers (including couple settlements) so subsequent sc_bank_stmt can suppress duplicates
    skipped_ref_entries: list[dict[str, Any]] = []
    if parser_id in ("sc_transfer_tx", "sinopac_dawho_tx"):
        all_suppressed = list(skipped) + [(tx, reason) for tx, reason, _ in couple_settlements]
        for tx, reason in all_suppressed:
            cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
            entry = {
                "kind": "skipped_transfer_ref",
                "bank": tx.bank or "",
                "date": tx.date,
                "amount": float(tx.amount),
                "reason": reason,
            }
            skipped_ref_entries.append(entry)
            if skipped_transfer_refs is not None and tx.bank and cents > 0:
                k = (tx.bank, tx.date, cents)
                skipped_transfer_refs[k] = skipped_transfer_refs.get(k, 0) + 1

    checksum_payload = [c.to_dict() for c in parsed.checksums] + skipped_ref_entries

    if not kept and (skipped or cutover_skipped or couple_settlements):
        if couple_settlements:
            status_skip = "processed"
        else:
            status_skip = "skipped_transfer" if skipped else "skipped_excluded"
        if not dry_run:
            repo.ingest_source_batch(
                {
                    **src_base,
                    "status": status_skip,
                    "parsed_count": len(parsed.transactions),
                    "checksum_ok": parsed.checksum_ok,
                    "checksum_details": checksum_payload,
                },
                [],
                [],
            )
            if status_skip == "processed":
                health["sources_processed"] = int(health.get("sources_processed", 0)) + 1
        return status_skip, False, False, existing

    known_einvoice_ids = (
        repo.get_known_einvoice_ids()
        if parser_id == "mof_einvoice" and hasattr(repo, "get_known_einvoice_ids")
        else None
    )
    if not isinstance(known_einvoice_ids, set):
        known_einvoice_ids = None

    plan = reconcile_source(
        parser_id=parser_id,
        owner=owner_cfg.owner,
        period_or_ext=period_or_ext,
        transactions=kept,
        existing_expenses=existing,
        rules=rules,
        known_einvoice_ids=known_einvoice_ids,
    )
    if db_rules is None:
        db_rules = repo.get_classification_rules() if hasattr(repo, "get_classification_rules") else []
    if confirmed_recurring is None:
        all_rec = repo.get_recurring_bills() if hasattr(repo, "get_recurring_bills") else []
        confirmed_recurring = [r for r in all_rec if isinstance(r, dict) and r.get("status") == "confirmed"]

    classified_inserts = classify_transactions(
        plan.inserts,
        rules=rules,
        categories=categories,
        goals=goals,
        recent_reviewed=recent_reviewed,
        use_llm=use_llm,
        gemini_api_key=gemini_key,
        db_rules=db_rules,
        confirmed_recurring=confirmed_recurring,
    )

    # Re-classify unreviewed expenses enriched with e-invoice line items or upgraded concrete store names
    existing_by_id = {e.id: e for e in existing}
    enriched_reconciles = list(plan.reconciles)
    reclass_targets: list[tuple[int, dict[str, Any]]] = []
    for r_idx, rec_item in enumerate(enriched_reconciles):
        patch_items = (rec_item.get("metadata_patch") or {}).get("items") or []
        upgraded_store_name = str(rec_item.get("new_store_name") or "").strip()
        target_exp = existing_by_id.get(str(rec_item.get("target_expense_id") or ""))
        if (patch_items or upgraded_store_name) and target_exp and not target_exp.is_reviewed:
            reclass_targets.append((r_idx, {
                "date": target_exp.date,
                "store_name": upgraded_store_name or target_exp.store_name,
                "amount": float(target_exp.amount),
                "currency": "TWD",
                "paid_by": target_exp.paid_by,
                "paid_for": getattr(target_exp, "paid_for", "Both") or "Both",
                "is_reviewed": False,
                "is_duplicate": bool(getattr(target_exp, "is_duplicate", False)),
                "metadata": {**target_exp.metadata, "items": patch_items or target_exp.metadata.get("items") or []},
            }))
    if reclass_targets:
        reclassified = classify_transactions(
            [t for _, t in reclass_targets],
            rules=rules,
            categories=categories,
            goals=goals,
            recent_reviewed=recent_reviewed,
            use_llm=use_llm,
            gemini_api_key=gemini_key,
            db_rules=db_rules,
            confirmed_recurring=confirmed_recurring,
        )
        for (r_idx, _), new_cls in zip(reclass_targets, reclassified):
            if new_cls.get("category_id"):
                merged_patch = dict(enriched_reconciles[r_idx].get("metadata_patch") or {})
                new_meta = new_cls.get("metadata") or {}
                if new_meta.get("classification"):
                    merged_patch["classification"] = new_meta["classification"]
                if new_cls.get("is_reviewed") is True and new_meta.get("auto_approved") is True:
                    merged_patch["auto_approved"] = True
                    merged_patch["auto_approve_reason"] = new_meta.get("auto_approve_reason")
                enriched_reconciles[r_idx] = {
                    **enriched_reconciles[r_idx],
                    "suggested_category_id": new_cls["category_id"],
                    "auto_approve": bool(new_cls.get("is_reviewed") is True and new_meta.get("auto_approved") is True),
                    "metadata_patch": merged_patch,
                }

    if dry_run:
        print(
            f"[DRY-RUN] {owner_cfg.owner} {parser_id} ({label[:35]}): "
            f"parsed={len(parsed.transactions)}, kept={len(kept)}, skipped_xfer={len(skipped)}, "
            f"inserts={len(classified_inserts)}, reconciles={len(enriched_reconciles)}, checksum_ok={parsed.checksum_ok}"
        )
        return "dry_run", False, False, existing

    res = repo.ingest_source_batch(
        {
            **src_base,
            "status": "processed",
            "parsed_count": len(parsed.transactions),
            "checksum_ok": parsed.checksum_ok,
            "checksum_details": checksum_payload,
        },
        classified_inserts,
        enriched_reconciles,
    )
    ins = int(res.get("inserted") or 0)
    rec = int(res.get("reconciled") or 0)
    health["sources_processed"] += 1
    health["expenses_inserted"] += ins
    health["expenses_reconciled"] += rec
    stmt_inserted = parser_id.endswith(("_stmt", "_local")) and ins > 0
    refreshed = repo.get_existing_expenses(since_date="2025-01-01")
    return "processed", False, stmt_inserted, refreshed


def _run_gmail_for_owner(
    *,
    owner_cfg: OwnerConfig,
    args: argparse.Namespace,
    scoped_source: dict[str, Any] | None,
    processed_map: dict[tuple[str, str, int], str],
    accounts: AccountsConfig,
    rules: RulesConfig,
    repo: SupabaseRepo,
    existing: list[ExistingExpense],
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    recent_reviewed: list[dict[str, Any]],
    use_llm: bool,
    gemini_key: str | None,
    health: dict[str, Any],
    skipped_transfer_refs: dict[tuple[str, str, int], int] | None = None,
) -> tuple[bool, bool, bool, list[ExistingExpense]]:
    """Run Gmail ingestion for one owner. Returns (had_auth_error, had_partial_failure, had_stmt_insert, existing)."""
    owner_key = owner_cfg.owner.lower()
    had_auth_error = False
    had_partial_failure = False
    had_stmt_insert = False

    client = GwsGmailClient(owner_cfg.gws_config_dir)
    try:
        client.probe_profile()
        health["gws_auth_ok"][owner_key] = True
    except GwsAuthError as exc:
        health["gws_auth_ok"][owner_key] = False
        health["failures"].append({"owner": owner_cfg.owner, "channel": "gmail", "error": str(exc)})
        had_auth_error = True
        had_partial_failure = True
        if not args.dry_run:
            notify_macos("Finance Ingest Auth Error", f"{owner_cfg.owner} Gmail 授權失效，請重跑 gws auth login")
        return had_auth_error, had_partial_failure, had_stmt_insert, existing

    if scoped_source:
        mids = [str(scoped_source["external_id"])]
    else:
        since_iso = args.since or repo.get_dynamic_since_date("gmail", owner_cfg.owner, args.lookback_days)
        since_slash = since_iso.replace("-", "/")
        query = GMAIL_CANDIDATE_QUERY_TEMPLATE.format(since_slash=since_slash)
        until_iso = getattr(args, "until", None)
        if until_iso:
            query = f"{query} before:{until_iso.replace('-', '/')}"
        max_res = int(getattr(args, "max_results", 0) or (2000 if args.since else 200))
        mids = client.list_message_ids(query, max_results=max_res)

    candidates: list[dict[str, Any]] = []
    for mid in mids:
        if not scoped_source:
            prev_status = processed_map.get(("gmail", mid, 0))
            if prev_status in SKIP_DONE_STATUSES:
                continue
            if prev_status in RETRYABLE_FAILED_STATUSES and not args.reprocess_failed:
                continue
        md = client.get_metadata(mid)
        parser_id = route_gmail_message(md.sender, md.subject, [])
        if parser_id == "unknown":
            continue
        src_dt = datetime.fromtimestamp(md.internal_date_ms / 1000.0, tz=timezone.utc).isoformat() if md.internal_date_ms else None
        candidates.append({
            "mid": mid,
            "parser_id": parser_id,
            "source_type": PARSER_SOURCE_TYPE.get(parser_id, "other"),
            "source_date": src_dt or "",
            "sender": md.sender,
            "subject": md.subject,
        })

    ordered = sort_sources_for_processing(candidates)
    seen_richart_hashes: set[str] = set()

    for item in ordered:
        mid = item["mid"]
        parser_id = item["parser_id"]
        persisted_parser_id = (
            _resolve_reminder_parser_id(str(item.get("sender") or ""), str(item.get("subject") or ""))
            if parser_id == "notified_reminder"
            else parser_id
        )
        src_base = {
            "channel": "gmail",
            "owner": owner_cfg.owner,
            "external_id": mid,
            "attachment_index": 0,
            "content_hash": None,
            "parser_id": persisted_parser_id,
            "source_date": item["source_date"] or None,
            "subject_or_filename": item["subject"][:160],
        }

        if parser_id in ("excluded_list", "notified_reminder"):
            status = "skipped_excluded" if parser_id == "excluded_list" else "notified_reminder"
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": status}, [], [])
                if status == "notified_reminder":
                    notify_macos("Finance Ingest 帳單提醒", f"{owner_cfg.owner}: {item['subject'][:60]}")
            continue

        if parser_id not in SUPPORTED_GMAIL_PARSERS:
            continue

        try:
            html_body, attachments = client.get_full_message(mid)
            att_bytes: bytes | None = None
            if parser_id == "mof_einvoice":
                target_att = next(
                    (a for a in attachments if a.filename.lower().endswith((".csv", ".txt"))),
                    attachments[0] if attachments else None,
                )
                if target_att:
                    att_bytes = client.download_attachment(mid, target_att.attachment_id)
            elif parser_id == "taishin_richart_xls":
                target_att = next(
                    (a for a in attachments if a.filename.lower().endswith((".zip", ".xls"))),
                    attachments[0] if attachments else None,
                )
                if target_att:
                    att_bytes = client.download_attachment(mid, target_att.attachment_id)
            elif parser_id in PARSER_PASSWORD_ROLE:
                target_att = next(
                    (
                        a for a in attachments
                        if a.filename.lower().endswith(".pdf")
                        and "paymentslip" not in a.filename.lower()
                        and "繳款聯" not in a.filename
                    ),
                    None,
                )
                if target_att:
                    att_bytes = client.download_attachment(mid, target_att.attachment_id)

            if att_bytes:
                src_base["content_hash"] = hashlib.sha256(att_bytes).hexdigest()
                if parser_id == "taishin_richart_xls":
                    if src_base["content_hash"] in seen_richart_hashes:
                        if not args.dry_run:
                            repo.ingest_source_batch({**src_base, "status": "skipped_duplicate"}, [], [])
                        continue
                    seen_richart_hashes.add(src_base["content_hash"])

            parsed = _parse_gmail_item(
                parser_id=parser_id,
                owner_cfg=owner_cfg,
                html_body=html_body,
                attachment_bytes=att_bytes,
            )

            _, partial, stmt_ins, existing = _ingest_parsed_result(
                parsed=parsed,
                src_base=src_base,
                period_or_ext=parsed.statement_period or mid,
                label=item["subject"],
                owner_cfg=owner_cfg,
                accounts=accounts,
                rules=rules,
                repo=repo,
                existing=existing,
                categories=categories,
                goals=goals,
                recent_reviewed=recent_reviewed,
                use_llm=use_llm,
                gemini_key=gemini_key,
                dry_run=args.dry_run,
                allow_checksum_mismatch=args.allow_checksum_mismatch,
                health=health,
                skipped_transfer_refs=skipped_transfer_refs,
                cutover_date=getattr(args, "cutover_date", DEFAULT_CUTOVER_DATE) or None,
            )
            if partial:
                had_partial_failure = True
            if stmt_ins:
                had_stmt_insert = True

        except KeychainLockedError:
            health["keychain_locked"] = True
            had_partial_failure = True
            break
        except (KeychainNotFoundError, InvalidPdfPasswordError) as exc:
            had_partial_failure = True
            health["failures"].append({"owner": owner_cfg.owner, "parser_id": parser_id, "error": str(exc)})
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": "needs_password", "error_message": str(exc)[:200]}, [], [])
                notify_macos("Finance Ingest 需補密碼", f"{owner_cfg.owner} {parser_id} 解密失敗")
        except Exception as exc:
            had_partial_failure = True
            health["failures"].append({"owner": owner_cfg.owner, "parser_id": parser_id, "error": str(exc)})
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": "failed", "error_message": str(exc)[:200]}, [], [])

    return had_auth_error, had_partial_failure, had_stmt_insert, existing


def _extract_local_pdf_text(pdf_bytes: bytes, owner_cfg: OwnerConfig) -> str:
    """Decrypt a local inbox PDF in memory trying id_upper, hsbc_stmt Keychain secrets, then unencrypted."""
    candidate_keys = [k for k in ("id_upper", "hsbc_stmt") if owner_cfg.keychain_keys.get(k)]
    if not candidate_keys:
        # Allow unencrypted PDFs when no keychain slots are configured, otherwise raise KeychainNotFoundError
        try:
            return extract_pdf_text_in_memory(pdf_bytes, password=None)
        except InvalidPdfPasswordError as exc:
            raise KeychainNotFoundError(f"No keychain key mapping for {owner_cfg.owner} local PDF") from exc

    last_pwd_err: Exception | None = None
    missing_err: KeychainNotFoundError | None = None
    tried_pwds: set[str] = set()
    for key_slot in candidate_keys:
        kc_key = owner_cfg.keychain_keys[key_slot]
        try:
            pwd = get_secret(kc_key)
        except KeychainNotFoundError as exc:
            missing_err = exc
            continue
        if pwd in tried_pwds:
            continue
        tried_pwds.add(pwd)
        try:
            return extract_pdf_text_in_memory(pdf_bytes, password=pwd)
        except InvalidPdfPasswordError as exc:
            last_pwd_err = exc
            continue

    if last_pwd_err is not None and tried_pwds:
        raise last_pwd_err
    if missing_err is not None:
        raise missing_err
    raise InvalidPdfPasswordError("Failed to decrypt local PDF with configured Keychain secrets")


def _run_local_folder_for_owner(
    *,
    owner_cfg: OwnerConfig,
    args: argparse.Namespace,
    scoped_source: dict[str, Any] | None,
    processed_map: dict[tuple[str, str, int], str],
    accounts: AccountsConfig,
    rules: RulesConfig,
    repo: SupabaseRepo,
    existing: list[ExistingExpense],
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    recent_reviewed: list[dict[str, Any]],
    use_llm: bool,
    gemini_key: str | None,
    health: dict[str, Any],
) -> tuple[bool, bool, list[ExistingExpense]]:
    """Scan local_inbox_dir for Fubon/HSBC CC PDFs with SHA-256 deduplication and zero-LLM unknown rejection."""
    had_partial_failure = False
    had_stmt_insert = False

    if not owner_cfg.local_inbox_dir:
        return had_partial_failure, had_stmt_insert, existing

    inbox_dir = Path(owner_cfg.local_inbox_dir).expanduser()
    if not inbox_dir.exists() or not inbox_dir.is_dir():
        if scoped_source:
            had_partial_failure = True
            health["failures"].append({
                "owner": owner_cfg.owner,
                "parser_id": str(scoped_source.get("parser_id") or "fubon_cc_local"),
                "error": "local_inbox_dir does not exist",
            })
        return had_partial_failure, had_stmt_insert, existing

    if scoped_source:
        pdf_paths = [inbox_dir / str(scoped_source["external_id"])]
    else:
        pdf_paths = sorted(
            (p for p in inbox_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"),
            key=lambda p: p.name,
        )

    if not pdf_paths:
        return had_partial_failure, had_stmt_insert, existing

    processed_hashes = repo.get_processed_content_hashes(owner_cfg.owner)

    for pdf_path in pdf_paths:
        filename = pdf_path.name
        if not scoped_source:
            prev_status = processed_map.get(("local_folder", filename, 0))
            if prev_status in SKIP_DONE_STATUSES:
                continue
            if prev_status in RETRYABLE_FAILED_STATUSES and not args.reprocess_failed:
                continue

        default_parser_id = "hsbc_cc_local" if "hsbc" in filename.lower() else "fubon_cc_local"
        src_base: dict[str, Any] = {
            "channel": "local_folder",
            "owner": owner_cfg.owner,
            "external_id": filename,
            "attachment_index": 0,
            "content_hash": None,
            "parser_id": default_parser_id,
            "source_date": None,
            "subject_or_filename": filename[:160],
        }

        try:
            if not pdf_path.is_file():
                raise FileNotFoundError(f"Local PDF not found: {filename}")

            pdf_bytes = pdf_path.read_bytes()
            content_hash = hashlib.sha256(pdf_bytes).hexdigest()
            src_base["content_hash"] = content_hash
            src_base["source_date"] = datetime.fromtimestamp(pdf_path.stat().st_mtime, tz=timezone.utc).isoformat()

            if not scoped_source and content_hash in processed_hashes and processed_hashes[content_hash] != filename:
                if not args.dry_run:
                    repo.ingest_source_batch({**src_base, "status": "skipped_duplicate"}, [], [])
                continue

            pdf_text = _extract_local_pdf_text(pdf_bytes, owner_cfg)

            if is_fubon_cc_pdf_text(pdf_text):
                src_base["parser_id"] = "fubon_cc_local"
                parsed = parse_fubon_cc_stmt_text(pdf_text, owner=owner_cfg.owner)  # type: ignore[arg-type]
            elif is_hsbc_cc_pdf_text(pdf_text):
                src_base["parser_id"] = "hsbc_cc_local"
                parsed = parse_hsbc_cc_local_text(pdf_text, owner=owner_cfg.owner)  # type: ignore[arg-type]
            else:
                had_partial_failure = True
                err_msg = "Unknown local PDF format (never sent to LLM)"
                health["failures"].append({"owner": owner_cfg.owner, "parser_id": src_base["parser_id"], "error": err_msg})
                if not args.dry_run:
                    repo.ingest_source_batch({**src_base, "status": "failed", "error_message": err_msg}, [], [])
                continue

            status_out, partial, stmt_ins, existing = _ingest_parsed_result(
                parsed=parsed,
                src_base=src_base,
                period_or_ext=parsed.statement_period or filename,
                label=filename,
                owner_cfg=owner_cfg,
                accounts=accounts,
                rules=rules,
                repo=repo,
                existing=existing,
                categories=categories,
                goals=goals,
                recent_reviewed=recent_reviewed,
                use_llm=use_llm,
                gemini_key=gemini_key,
                dry_run=args.dry_run,
                allow_checksum_mismatch=args.allow_checksum_mismatch,
                health=health,
                cutover_date=getattr(args, "cutover_date", DEFAULT_CUTOVER_DATE) or None,
            )
            if partial:
                had_partial_failure = True
            if stmt_ins:
                had_stmt_insert = True
            if status_out in ("processed", "skipped_transfer"):
                processed_hashes[content_hash] = filename

        except KeychainLockedError:
            health["keychain_locked"] = True
            had_partial_failure = True
            break
        except (KeychainNotFoundError, InvalidPdfPasswordError) as exc:
            had_partial_failure = True
            health["failures"].append({"owner": owner_cfg.owner, "parser_id": src_base["parser_id"], "error": str(exc)})
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": "needs_password", "error_message": str(exc)[:200]}, [], [])
                notify_macos("Finance Ingest 需補密碼", f"{owner_cfg.owner} {src_base['parser_id']} 解密失敗")
        except Exception as exc:
            had_partial_failure = True
            health["failures"].append({"owner": owner_cfg.owner, "parser_id": src_base["parser_id"], "error": str(exc)})
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": "failed", "error_message": str(exc)[:200]}, [], [])

    return had_partial_failure, had_stmt_insert, existing


def _run_recurring_for_owner(
    *,
    owner_cfg: OwnerConfig,
    args: argparse.Namespace,
    scoped_source: dict[str, Any] | None,
    processed_map: dict[tuple[str, str, int], str],
    accounts: AccountsConfig,
    rules: RulesConfig,
    repo: SupabaseRepo,
    existing: list[ExistingExpense],
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    recent_reviewed: list[dict[str, Any]],
    use_llm: bool,
    gemini_key: str | None,
    health: dict[str, Any],
) -> tuple[bool, list[ExistingExpense]]:
    """Evaluate recurring rules (e.g., ctbc_mortgage) for an owner."""
    had_partial_failure = False
    candidate_results: list[tuple[StatementResult, str]] = []

    if scoped_source:
        ext_id = str(scoped_source["external_id"])
        rule_id = ext_id.split(":", 1)[0] if ":" in ext_id else "recurring"
        try:
            if ":" not in ext_id:
                raise ValueError(f"Invalid recurring external_id: {ext_id}")
            rule_id, yyyy_mm = ext_id.split(":", 1)
            if not re.fullmatch(r"\d{4}-\d{2}", yyyy_mm):
                raise ValueError(f"Invalid recurring period in external_id: {ext_id}")
            y, m = int(yyyy_mm[:4]), int(yyyy_mm[5:7])
            if not (1 <= m <= 12):
                raise ValueError(f"Invalid recurring month in external_id: {ext_id}")
            matching_rules = [r for r in rules.recurring_rules if r.id == rule_id and r.owner == owner_cfg.owner]
            if not matching_rules:
                raise ValueError(f"Recurring rule '{rule_id}' not found for {owner_cfg.owner}")
            month_end = date(y, m, calendar.monthrange(y, m)[1])
            for rule in matching_rules:
                for parsed in generate_recurring_mortgage_transactions(rule, as_of_date=month_end):
                    if parsed.statement_period == yyyy_mm:
                        candidate_results.append((parsed, rule.store_name))
        except Exception as exc:
            had_partial_failure = True
            err_msg = str(exc)[:200]
            health["failures"].append({
                "owner": owner_cfg.owner,
                "parser_id": rule_id or "recurring",
                "error": err_msg,
            })
            if not args.dry_run:
                repo.ingest_source_batch(
                    {
                        "channel": "recurring",
                        "owner": owner_cfg.owner,
                        "external_id": ext_id,
                        "attachment_index": 0,
                        "content_hash": None,
                        "parser_id": rule_id or "recurring",
                        "source_date": None,
                        "subject_or_filename": ext_id[:160],
                        "status": "failed",
                        "error_message": err_msg,
                    },
                    [],
                    [],
                )
            return had_partial_failure, existing
    else:
        as_of = _today()
        since_ym_override = args.since[:7] if args.since else None
        for rule in rules.recurring_rules:
            if rule.owner != owner_cfg.owner or not rule.enabled or rule.amount <= 0:
                continue
            since_month = max(rule.start_month, since_ym_override) if since_ym_override else rule.start_month
            for parsed in generate_recurring_mortgage_transactions(rule, as_of_date=as_of):
                ym = parsed.statement_period or ""
                if ym < since_month:
                    continue
                candidate_results.append((parsed, rule.store_name))

    for parsed, store_label in candidate_results:
        yyyy_mm = parsed.statement_period or ""
        ext_id = f"{parsed.parser_id}:{yyyy_mm}"
        if not scoped_source:
            prev_status = processed_map.get(("recurring", ext_id, 0))
            if prev_status in SKIP_DONE_STATUSES:
                continue
            if prev_status in RETRYABLE_FAILED_STATUSES and not args.reprocess_failed:
                continue

        tx_date = parsed.transactions[0].date if parsed.transactions else f"{yyyy_mm}-01"
        src_base: dict[str, Any] = {
            "channel": "recurring",
            "owner": owner_cfg.owner,
            "external_id": ext_id,
            "attachment_index": 0,
            "content_hash": None,
            "parser_id": parsed.parser_id,
            "source_date": f"{tx_date}T00:00:00+00:00",
            "subject_or_filename": f"{store_label} ({yyyy_mm})"[:160],
        }
        try:
            _, partial, _, existing = _ingest_parsed_result(
                parsed=parsed,
                src_base=src_base,
                period_or_ext=yyyy_mm,
                label=f"{store_label} {yyyy_mm}",
                owner_cfg=owner_cfg,
                accounts=accounts,
                rules=rules,
                repo=repo,
                existing=existing,
                categories=categories,
                goals=goals,
                recent_reviewed=recent_reviewed,
                use_llm=use_llm,
                gemini_key=gemini_key,
                dry_run=args.dry_run,
                allow_checksum_mismatch=args.allow_checksum_mismatch,
                health=health,
                cutover_date=getattr(args, "cutover_date", DEFAULT_CUTOVER_DATE) or None,
            )
            if partial:
                had_partial_failure = True
        except Exception as exc:
            had_partial_failure = True
            health["failures"].append({"owner": owner_cfg.owner, "parser_id": parsed.parser_id, "error": str(exc)})
            if not args.dry_run:
                repo.ingest_source_batch({**src_base, "status": "failed", "error_message": str(exc)[:200]}, [], [])

    return had_partial_failure, existing


def cmd_run(args: argparse.Namespace) -> int:
    if args.allow_checksum_mismatch and not args.source_id:
        print("ERROR: --allow-checksum-mismatch requires --source-id <UUID>", file=sys.stderr)
        return 2

    accounts, rules = _load_configs()
    owners = _select_owners(accounts, args.owner)

    try:
        lock_ctx = acquire_nonblocking_lock()
        lock_ctx.__enter__()
    except AlreadyRunningError as exc:
        print(str(exc))
        if not args.dry_run:
            write_health({"status": "skipped_locked"})
        return 0

    repo: SupabaseRepo | None = None
    health: dict[str, Any] = {
        "status": "ok",
        "gws_auth_ok": {},
        "keychain_locked": False,
        "sources_processed": 0,
        "expenses_inserted": 0,
        "expenses_reconciled": 0,
        "failures": [],
    }
    had_auth_error = False
    had_partial_failure = False
    had_stmt_insert = False

    try:
        try:
            repo = _make_repo(args.schema)
        except KeychainLockedError:
            health["keychain_locked"] = True
            health["status"] = "partial_failure"
            if not args.dry_run:
                write_health(health)
            return 1

        # If --source-id is provided, strictly scope execution to that single ingestion_sources record
        scoped_source: dict[str, Any] | None = None
        if args.source_id:
            scoped_source = repo.get_source_by_id(args.source_id)
            if not scoped_source:
                print(f"ERROR: source-id {args.source_id} not found in {args.schema}.ingestion_sources", file=sys.stderr)
                return 2
            owners = [o for o in owners if o.owner == scoped_source["owner"]]

        categories = repo.get_categories()
        goals = repo.get_goals()
        recent_reviewed = repo.get_recent_reviewed_expenses(180)
        gemini_key: str | None = None
        use_llm = (not args.dry_run) or args.with_llm
        if use_llm:
            try:
                gemini_key = get_secret("gemini_api_key", env_fallback="GEMINI_API_KEY")
            except (KeychainNotFoundError, KeychainLockedError):
                gemini_key = None

        channel_arg = getattr(args, "channel", "all")

        for owner_cfg in owners:
            processed_map = repo.get_processed_source_keys(owner_cfg.owner)
            existing = repo.get_existing_expenses(since_date="2025-01-01")
            skipped_refs = repo.get_skipped_transfer_refs(owner_cfg.owner) if hasattr(repo, "get_skipped_transfer_refs") else {}
            if not isinstance(skipped_refs, dict):
                skipped_refs = {}

            if scoped_source:
                scoped_channel = str(scoped_source.get("channel") or "gmail")
                run_gmail = scoped_channel == "gmail"
                run_local = scoped_channel == "local_folder"
                run_recurring = scoped_channel == "recurring"
            else:
                run_gmail = channel_arg in ("all", "gmail")
                run_local = channel_arg in ("all", "local_folder")
                run_recurring = channel_arg in ("all", "recurring")

            if run_gmail:
                auth_err, partial, stmt_ins, existing = _run_gmail_for_owner(
                    owner_cfg=owner_cfg,
                    args=args,
                    scoped_source=scoped_source,
                    processed_map=processed_map,
                    accounts=accounts,
                    rules=rules,
                    repo=repo,
                    existing=existing,
                    categories=categories,
                    goals=goals,
                    recent_reviewed=recent_reviewed,
                    use_llm=use_llm,
                    gemini_key=gemini_key,
                    health=health,
                    skipped_transfer_refs=skipped_refs,
                )
                if auth_err:
                    had_auth_error = True
                if partial:
                    had_partial_failure = True
                if stmt_ins:
                    had_stmt_insert = True

            if run_local:
                partial, stmt_ins, existing = _run_local_folder_for_owner(
                    owner_cfg=owner_cfg,
                    args=args,
                    scoped_source=scoped_source,
                    processed_map=processed_map,
                    accounts=accounts,
                    rules=rules,
                    repo=repo,
                    existing=existing,
                    categories=categories,
                    goals=goals,
                    recent_reviewed=recent_reviewed,
                    use_llm=use_llm,
                    gemini_key=gemini_key,
                    health=health,
                )
                if partial:
                    had_partial_failure = True
                if stmt_ins:
                    had_stmt_insert = True

            if run_recurring:
                partial, existing = _run_recurring_for_owner(
                    owner_cfg=owner_cfg,
                    args=args,
                    scoped_source=scoped_source,
                    processed_map=processed_map,
                    accounts=accounts,
                    rules=rules,
                    repo=repo,
                    existing=existing,
                    categories=categories,
                    goals=goals,
                    recent_reviewed=recent_reviewed,
                    use_llm=use_llm,
                    gemini_key=gemini_key,
                    health=health,
                )
                if partial:
                    had_partial_failure = True

        if had_auth_error and health["sources_processed"] == 0:
            health["status"] = "auth_error"
            exit_code = 1
        elif had_partial_failure or health["keychain_locked"]:
            health["status"] = "partial_failure"
            exit_code = 1
        else:
            health["status"] = "ok"
            exit_code = 0

        if not args.dry_run:
            write_health(health)
            if had_stmt_insert and health["expenses_inserted"] > 0:
                notify_macos("Finance Ingest 入帳完成", f"已匯入 {health['expenses_inserted']} 筆新消費至待確認清單")

        return exit_code
    except Exception as exc:
        health["status"] = "fatal"
        health["failures"].append({"error": str(exc)[:200]})
        if not args.dry_run:
            write_health(health)
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    finally:
        if repo:
            repo.close()
        lock_ctx.__exit__(None, None, None)


def _count_local_inbox_pending(accounts: AccountsConfig, repo: SupabaseRepo) -> dict[str, int]:
    pending: dict[str, int] = {}
    for owner_name, owner_cfg in accounts.owners.items():
        if not owner_cfg.local_inbox_dir:
            pending[owner_name] = 0
            continue
        inbox_dir = Path(owner_cfg.local_inbox_dir).expanduser()
        if not inbox_dir.exists() or not inbox_dir.is_dir():
            pending[owner_name] = 0
            continue
        processed_map = repo.get_processed_source_keys(owner_name)
        count = 0
        for p in inbox_dir.iterdir():
            if p.is_file() and p.suffix.lower() == ".pdf":
                st = processed_map.get(("local_folder", p.name, 0))
                if st not in SKIP_DONE_STATUSES:
                    count += 1
        pending[owner_name] = count
    return pending


def cmd_status(args: argparse.Namespace) -> int:
    accounts, _ = _load_configs()
    repo = _make_repo(args.schema)
    try:
        health_data = read_health()
        summary = repo.get_status_summary(days=30)
        pending_local = _count_local_inbox_pending(accounts, repo)
        payload = {
            "schema": args.schema,
            "health": health_data,
            **summary,
            "local_inbox_pending": pending_local,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"=== Finance Ingest Status ({args.schema}) ===")
            if health_data:
                print(
                    f"Health: status={health_data.get('status')} last_run_at={health_data.get('last_run_at')} "
                    f"keychain_locked={health_data.get('keychain_locked')}"
                )
            else:
                print("Health: no health.json recorded yet")
            print(f"30-day counts ({summary['total_sources']} sources): {json.dumps(summary['counts_by_status'], ensure_ascii=False)}")
            print(f"Watermarks: {json.dumps(summary['watermarks'], ensure_ascii=False)}")
            print(f"Local inbox pending PDFs: {json.dumps(pending_local, ensure_ascii=False)}")
            if summary["anomalies"]:
                print("Anomalies (sanitized):")
                for a in summary["anomalies"]:
                    print(f"  - [{a['status']}] {a['owner']} {a['channel']}/{a['parser_id']} ({a['id']})")
            else:
                print("Anomalies: none")
    finally:
        repo.close()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    _load_configs()
    repo = _make_repo(args.schema)
    try:
        deleted = repo.replay_source_rollback_unreviewed(args.source_id)
        print(f"Rolled back {deleted} unreviewed expense(s) and marked source {args.source_id} for reprocess.")
    finally:
        repo.close()
    return 0


def _select_statement_pdf(attachments: list[Any]) -> Any | None:
    return next(
        (
            a
            for a in attachments
            if a.filename.lower().endswith(".pdf")
            and "paymentslip" not in a.filename.lower()
            and "繳款聯" not in a.filename
        ),
        None,
    )


def cmd_detect_recurring(args: argparse.Namespace) -> int:
    """Analyze expense & optional Gmail history to detect monthly/bi-monthly/quarterly/annual fixed bills."""
    from datetime import timedelta
    from finance_ingest.recurring_detector import (
        RecurringEvent,
        detect_recurring_bills,
        merge_detected_with_existing,
    )

    accounts, _ = _load_configs()
    owners = _select_owners(accounts, args.owner)
    repo = _make_repo(args.schema)
    try:
        events: list[RecurringEvent] = []
        # 1. Load historical expenses from target schema
        db_rows = repo._get_all(
            "expenses",
            {
                "select": "date,store_name,amount,paid_by,category_id,is_dismissed,metadata",
                "is_dismissed": "eq.false",
            },
        )
        owner_set = {o.owner for o in owners}
        for r in db_rows:
            ow = str(r.get("paid_by") or "")
            if ow not in owner_set:
                continue
            amt = Decimal(str(r.get("amount") or 0))
            if amt <= 0:
                continue
            meta = r.get("metadata") or {}
            events.append(
                RecurringEvent(
                    owner=ow,
                    source=str(meta.get("parser_id") or meta.get("source_type") or "db"),
                    merchant=str(r.get("store_name") or ""),
                    date=str(r["date"]),
                    amount=amt,
                    installment=meta.get("installment"),
                    category_id=r.get("category_id"),
                )
            )

        # 2. Optional deep Gmail scan (captures 12-month history & mortgage/housing transfers excluded from expenses)
        scan_months = int(getattr(args, "scan_gmail_months", 0) or 0)
        if scan_months > 0:
            since_dt = _today() - timedelta(days=scan_months * 31)
            since_slash = since_dt.strftime("%Y/%m/%d")
            for cfg in owners:
                client = GwsGmailClient(cfg.gws_config_dir)
                client.probe_profile()
                q_bank = (
                    f"(from:SCBTW.TW@sc.com OR from:mma@sinopac.com OR from:Service@sinopac.com) "
                    f"(轉帳 OR 預約 OR DAWHO OR 代扣繳) after:{since_slash}"
                )
                for mid in client.list_message_ids(q_bank, max_results=120):
                    md = client.get_metadata(mid)
                    pid = route_gmail_message(md.sender, md.subject, [])
                    if pid not in ("sc_transfer_tx", "sinopac_dawho_tx", "sinopac_autodebit"):
                        continue
                    html, _ = client.get_full_message(mid)
                    res = _parse_gmail_item(parser_id=pid, owner_cfg=cfg, html_body=html, attachment_bytes=None)
                    for tx in res.transactions:
                        if tx.amount > 0:
                            events.append(
                                RecurringEvent(
                                    owner=cfg.owner,
                                    source=pid,
                                    merchant=tx.store_name,
                                    date=tx.date,
                                    amount=tx.amount,
                                    counterparty_account=tx.counterparty_account or "",
                                    counterparty_name=tx.counterparty_name or "",
                                )
                            )

                q_cc = (
                    f"((from:webmaster@bhurecv.taishinbank.com.tw 台新信用卡電子帳單) OR "
                    f"(from:ebillservice@newebill.banksinopac.com.tw 信用卡 電子帳單)) after:{since_slash}"
                )
                for mid in client.list_message_ids(q_cc, max_results=30):
                    md = client.get_metadata(mid)
                    pid = route_gmail_message(md.sender, md.subject, [])
                    if pid not in ("taishin_cc_stmt", "sinopac_cc_stmt"):
                        continue
                    html, atts = client.get_full_message(mid)
                    target_att = _select_statement_pdf(atts)
                    if not target_att:
                        continue
                    pb = client.download_attachment(mid, target_att.attachment_id)
                    try:
                        res = _parse_gmail_item(parser_id=pid, owner_cfg=cfg, html_body=html, attachment_bytes=pb)
                    except (InvalidPdfPasswordError, KeychainNotFoundError, KeychainLockedError):
                        continue
                    for tx in res.transactions:
                        if tx.amount > 0:
                            events.append(
                                RecurringEvent(
                                    owner=cfg.owner,
                                    source=pid,
                                    merchant=tx.store_name,
                                    date=tx.date,
                                    amount=tx.amount,
                                    installment=(tx.raw_flags or {}).get("is_installment"),
                                )
                            )

        detected = detect_recurring_bills(events, as_of_date=_today())
        existing = [] if args.dry_run else repo.get_recurring_bills()
        payloads = merge_detected_with_existing(detected, existing)

        if args.json:
            print(json.dumps(payloads, ensure_ascii=False, indent=2))
        else:
            print(f"Detected {len(payloads)} recurring/fixed bill(s) for schema='{args.schema}':")
            for p in payloads:
                print(
                    f"  [{p['status']:9s}] [{p['bill_group']:16s}] {p['owner']:4s} | {p['cadence']:10s} | "
                    f"NT${p['expected_amount']:9,.0f} | n={p['observed_count']:2d} | next={p['next_expected_date']} | {p['name']}"
                )

        if not args.dry_run and payloads:
            upserted = repo.upsert_recurring_bills(payloads)
            print(f"Upserted {upserted} recurring_bills row(s) into {args.schema}.recurring_bills.")
    finally:
        repo.close()
    return 0


def cmd_apply_rules(args: argparse.Namespace) -> int:
    """Seed deterministic rules, learn 2x human rules, and conservatively auto-lock unreviewed expenses."""
    _, rules = _load_configs()
    repo = _make_repo(args.schema)
    try:
        categories = repo.get_categories()
        goals = repo.get_goals()
        existing_rules = repo.get_classification_rules()
        confirmed_recurring = [
            r for r in repo.get_recurring_bills() if isinstance(r, dict) and r.get("status") == "confirmed"
        ]

        seeded_count = 0
        if args.seed:
            seed_payloads = build_seed_rules(rules, categories)
            if not args.dry_run and seed_payloads:
                seeded_count = repo.insert_classification_rules_ignore_existing(seed_payloads)
            else:
                existing_keys = {str(r.get("rule_key") or "") for r in existing_rules}
                seeded_count = sum(1 for p in seed_payloads if p["rule_key"] not in existing_keys)
                existing_rules = list(existing_rules) + [p for p in seed_payloads if p["rule_key"] not in existing_keys]
            if not args.dry_run:
                existing_rules = repo.get_classification_rules()

        learned_count = 0
        learned_payloads: list[dict[str, Any]] = []
        if args.learn:
            human_reviewed = repo.get_human_reviewed_expenses()
            learned_payloads = detect_auto_learned_rules(
                human_reviewed,
                rules=rules,
                existing_rules=existing_rules,
                categories=categories,
            )
            if not args.dry_run and learned_payloads:
                learned_count = repo.insert_classification_rules_ignore_existing(learned_payloads)
                existing_rules = repo.get_classification_rules()
            else:
                learned_count = len(learned_payloads)
                existing_rules = list(existing_rules) + learned_payloads

        unreviewed = repo.get_unreviewed_automated_expenses()
        evaluated = classify_and_evaluate_auto_lock(
            unreviewed,
            rules=rules,
            categories=categories,
            goals=goals,
            db_rules=existing_rules,
            confirmed_recurring=confirmed_recurring,
        )

        auto_locked = 0
        repaired_category = 0
        by_method: dict[str, int] = defaultdict(int)
        by_blocked: dict[str, int] = defaultdict(int)

        for orig, ev in zip(unreviewed, evaluated):
            orig_cat = orig.get("category_id")
            new_cat = ev.get("category_id")
            will_lock = bool(ev.get("is_reviewed") is True and (ev.get("metadata") or {}).get("auto_approved") is True)
            cat_changed = bool(new_cat and new_cat != orig_cat)
            paid_for_changed = bool(ev.get("paid_for") and ev.get("paid_for") != orig.get("paid_for"))

            if will_lock:
                auto_locked += 1
                method = str(((ev.get("metadata") or {}).get("classification") or {}).get("method") or "rule")
                by_method[method] += 1
            else:
                reason = str((ev.get("metadata") or {}).get("auto_approve_blocked_reason") or "unmatched")
                by_blocked[reason] += 1

            if cat_changed:
                repaired_category += 1

            if not args.dry_run and (will_lock or cat_changed or paid_for_changed):
                patch: dict[str, Any] = {
                    "category_id": new_cat,
                    "paid_for": ev.get("paid_for") or orig.get("paid_for") or "Both",
                    "goal_id": ev.get("goal_id"),
                    "project_label": ev.get("project_label") or orig.get("project_label") or "general",
                    "metadata": ev.get("metadata") or {},
                }
                if will_lock:
                    patch["is_reviewed"] = True
                repo.patch_expense_fields(str(orig["id"]), patch)

        summary = {
            "schema": args.schema,
            "dry_run": bool(args.dry_run),
            "seeded_rules": seeded_count,
            "learned_rules": learned_count,
            "learned_rule_keys": [p["rule_key"] for p in learned_payloads],
            "total_rules_active": sum(1 for r in existing_rules if r.get("enabled", True)),
            "scanned_unreviewed": len(unreviewed),
            "auto_locked": auto_locked,
            "repaired_category": repaired_category,
            "remaining_unreviewed": len(unreviewed) - auto_locked,
            "auto_locked_by_method": dict(by_method),
            "remaining_by_reason": dict(by_blocked),
        }
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            tag = "[DRY-RUN] " if args.dry_run else ""
            print(
                f"{tag}apply-rules ({args.schema}): "
                f"seeded={seeded_count}, learned={learned_count}, active_rules={summary['total_rules_active']}, "
                f"scanned={len(unreviewed)}, auto_locked={auto_locked}, repaired_cat={repaired_category}, "
                f"remaining_unreviewed={summary['remaining_unreviewed']}"
            )
            print(f"  auto_locked_by_method: {dict(by_method)}")
            print(f"  remaining_by_reason:   {dict(by_blocked)}")
    finally:
        repo.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finance-ingest")
    sub = p.add_subparsers(dest="command", required=True)

    p_kc = sub.add_parser("setup-keychain", help="Store secrets/PDF passwords in macOS Keychain")
    p_kc.add_argument("--owner", choices=["all", "system", "kigo", "py"], default="all")
    p_kc.add_argument("--manual", action="store_true", help="Prompt each Keychain key individually instead of deriving from ID+birthday")
    p_kc.set_defaults(func=cmd_setup_keychain)

    p_audit = sub.add_parser("audit-gmail", help="Read-only Gmail audit of bank senders and routes")
    p_audit.add_argument("--owner", choices=["all", "kigo", "py"], default="all")
    p_audit.add_argument("--days", type=int, default=65)
    p_audit.set_defaults(func=cmd_audit_gmail)

    p_run = sub.add_parser("run", help="Fetch, parse, reconcile, classify, and upsert transactions")
    p_run.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_run.add_argument("--owner", choices=["all", "kigo", "py"], default="all")
    p_run.add_argument("--channel", choices=["all", "gmail", "local_folder", "recurring"], default="all")
    p_run.add_argument("--since", type=str, default=None, help="ISO YYYY-MM-DD override")
    p_run.add_argument("--until", type=str, default=None, help="Optional ISO YYYY-MM-DD exclusive upper bound for historical backfill")
    p_run.add_argument("--cutover-date", type=str, default=DEFAULT_CUTOVER_DATE, help="Skip transactions earlier than ISO YYYY-MM-DD (default 2026-04-01; pass empty string to disable)")
    p_run.add_argument("--max-results", type=int, default=0, help="Max Gmail messages to list per owner (0 = auto: 2000 with --since, else 200)")
    p_run.add_argument("--lookback-days", type=int, default=14)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--with-llm", action="store_true")
    p_run.add_argument("--reprocess-failed", action="store_true")
    p_run.add_argument("--source-id", type=str, default=None)
    p_run.add_argument("--allow-checksum-mismatch", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_st = sub.add_parser("status", help="Show health, 30-day counts, watermarks, and sanitized anomalies")
    p_st.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=cmd_status)

    p_rep = sub.add_parser("replay", help="Roll back unreviewed rows for a source and mark for reprocess")
    p_rep.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_rep.add_argument("--source-id", type=str, required=True)
    p_rep.set_defaults(func=cmd_replay)

    p_rec = sub.add_parser("detect-recurring", help="Analyze expense & Gmail history to detect monthly/bi-monthly/quarterly/annual fixed bills")
    p_rec.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_rec.add_argument("--owner", choices=["all", "kigo", "py"], default="all")
    p_rec.add_argument("--scan-gmail-months", type=int, default=0, help="Optional deep Gmail scan window in months (e.g. 12) including housing transfers")
    p_rec.add_argument("--dry-run", action="store_true")
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(func=cmd_detect_recurring)

    p_rules = sub.add_parser("apply-rules", help="Seed/learn deterministic rules and conservatively auto-lock qualifying unreviewed expenses")
    p_rules.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_rules.add_argument("--seed", action="store_true", help="Idempotently insert seed item/merchant rules without overwriting user overrides")
    p_rules.add_argument("--learn", action="store_true", help="Promote merchants with >=2 consecutive identical human reviews")
    p_rules.add_argument("--dry-run", action="store_true")
    p_rules.add_argument("--json", action="store_true")
    p_rules.set_defaults(func=cmd_apply_rules)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
