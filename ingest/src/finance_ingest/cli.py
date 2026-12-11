"""CLI entrypoint for finance-ingest (setup-keychain / audit-gmail / run / status / replay)."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import getpass
import hashlib
import json
from pathlib import Path
import sys
from typing import Any
from dotenv import load_dotenv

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
from finance_ingest.parsers.hsbc import parse_hsbc_cc_instant_html, parse_hsbc_stmt_text
from finance_ingest.parsers.mof_einvoice import parse_mof_einvoice_bytes
from finance_ingest.parsers.sc import parse_sc_bank_stmt_text, parse_sc_transfer_tx_html
from finance_ingest.parsers.sinopac import (
    parse_sinopac_bank_stmt_text,
    parse_sinopac_cc_instant_html,
    parse_sinopac_cc_stmt_text,
    parse_sinopac_dawho_tx_html,
)
from finance_ingest.parsers.taishin import parse_taishin_cc_stmt_text
from finance_ingest.reconciler import reconcile_source, sort_sources_for_processing
from finance_ingest.router import route_gmail_message
from finance_ingest.supabase_repo import SupabaseRepo
from finance_ingest.transfer_filter import filter_non_expenses

REPO_ROOT = Path(__file__).resolve().parents[3]
INGEST_ROOT = REPO_ROOT / "ingest"
DEFAULT_ACCOUNTS_PATH = INGEST_ROOT / "config" / "accounts.yaml"
FALLBACK_ACCOUNTS_PATH = INGEST_ROOT / "config" / "accounts.example.yaml"
DEFAULT_RULES_PATH = INGEST_ROOT / "config" / "rules.yaml"

GMAIL_CANDIDATE_QUERY_TEMPLATE = (
    "(電子帳單 OR 對帳單 OR 月結單 OR 信用卡帳單 OR 消費通知 OR 刷卡通知 OR 轉帳通知 OR DAWHO OR 台幣存款轉帳 OR 台幣轉帳預約 OR 發票彙整) "
    "after:{since_slash}"
)

PHASE1_PARSERS = {
    "mof_einvoice",
    "sinopac_cc_instant",
    "sinopac_cc_stmt",
    "sinopac_dawho_tx",
    "sinopac_bank_stmt",
    "hsbc_cc_instant",
    "hsbc_stmt",
    "taishin_cc_stmt",
    "sc_bank_stmt",
    "sc_transfer_tx",
}

PARSER_PASSWORD_ROLE = {
    "sinopac_cc_stmt": "id_upper",
    "sinopac_bank_stmt": "id_upper",
    "hsbc_stmt": "hsbc_stmt",
    "taishin_cc_stmt": "taishin_cc",
    "sc_bank_stmt": "id_upper",
}

PARSER_SOURCE_TYPE = {
    "sinopac_cc_instant": "cc_instant",
    "hsbc_cc_instant": "cc_instant",
    "sinopac_dawho_tx": "bank_tx",
    "sc_transfer_tx": "bank_tx",
    "sinopac_cc_stmt": "cc_stmt",
    "taishin_cc_stmt": "cc_stmt",
    "hsbc_stmt": "cc_stmt",
    "sinopac_bank_stmt": "bank_stmt",
    "sc_bank_stmt": "bank_stmt",
    "mof_einvoice": "mof_einvoice",
}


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


def cmd_setup_keychain(args: argparse.Namespace) -> int:
    key_map = {
        "system": ["supabase_url", "supabase_service_role_key", "gemini_api_key"],
        "kigo": ["kigo_id_upper", "kigo_taishin_cc", "kigo_dbs_cc", "kigo_hsbc_stmt"],
        "py": ["py_id_upper", "py_taishin_cc", "py_hsbc_stmt"],
    }
    targets = key_map[args.owner.lower()]
    print(f"Configuring macOS Keychain keys for '{args.owner}' (leave blank to skip):")
    for k in targets:
        val = getpass.getpass(f"  {k}: ").strip()
        if val:
            set_secret(k, val)
            print(f"    saved '{k}' to Keychain.")
    return 0


def cmd_audit_gmail(args: argparse.Namespace) -> int:
    accounts, _ = _load_configs()
    owners = _select_owners(accounts, args.owner)
    for cfg in owners:
        client = GwsGmailClient(cfg.gws_config_dir)
        email = client.probe_profile()
        print(f"\n=== Audit {cfg.owner} ({email}) — last {args.days} days ===")
        mids = client.list_message_ids(
            f"(電子帳單 OR 對帳單 OR 月結單 OR 消費通知 OR 轉帳通知 OR DAWHO OR 台幣存款轉帳 OR 台幣轉帳預約 OR 發票彙整) newer_than:{args.days}d",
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
    if parser_id == "hsbc_cc_instant":
        return parse_hsbc_cc_instant_html(html_body, owner=owner_lit)
    if parser_id == "sc_transfer_tx":
        return parse_sc_transfer_tx_html(html_body, owner=owner_lit)
    if parser_id == "mof_einvoice":
        if not attachment_bytes:
            raise ValueError("MOF e-invoice email missing attachment")
        return parse_mof_einvoice_bytes(attachment_bytes, owner=owner_lit)

    if not attachment_bytes:
        raise ValueError(f"{parser_id} email missing PDF attachment")
    role = PARSER_PASSWORD_ROLE.get(parser_id)
    pwd: str | None = None
    if role:
        kc_key = owner_cfg.keychain_keys.get(role)
        if not kc_key:
            raise KeychainNotFoundError(f"No keychain key mapping for {owner_cfg.owner}.{role}")
        pwd = get_secret(kc_key)
    pdf_text = extract_pdf_text_in_memory(attachment_bytes, password=pwd)

    if parser_id == "sinopac_cc_stmt":
        return parse_sinopac_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "sinopac_bank_stmt":
        return parse_sinopac_bank_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "hsbc_stmt":
        return parse_hsbc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "taishin_cc_stmt":
        return parse_taishin_cc_stmt_text(pdf_text, owner=owner_lit)
    if parser_id == "sc_bank_stmt":
        return parse_sc_bank_stmt_text(pdf_text, owner=owner_lit)
    raise ValueError(f"Unsupported Phase 1 parser: {parser_id}")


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

        for owner_cfg in owners:
            owner_key = owner_cfg.owner.lower()
            client = GwsGmailClient(owner_cfg.gws_config_dir)
            try:
                client.probe_profile()
                health["gws_auth_ok"][owner_key] = True
            except GwsAuthError as exc:
                health["gws_auth_ok"][owner_key] = False
                health["failures"].append({"owner": owner_cfg.owner, "error": str(exc)})
                had_partial_failure = True
                if not args.dry_run:
                    notify_macos("Finance Ingest Auth Error", f"{owner_cfg.owner} Gmail 授權失效，請重跑 gws auth login")
                continue

            processed_map = repo.get_processed_source_keys(owner_cfg.owner)
            if scoped_source:
                mids = [str(scoped_source["external_id"])]
            else:
                since_iso = args.since or repo.get_dynamic_since_date("gmail", owner_cfg.owner, args.lookback_days)
                since_slash = since_iso.replace("-", "/")
                mids = client.list_message_ids(GMAIL_CANDIDATE_QUERY_TEMPLATE.format(since_slash=since_slash), max_results=200)

            candidates: list[dict[str, Any]] = []
            for mid in mids:
                if not scoped_source:
                    prev_status = processed_map.get(("gmail", mid, 0))
                    if prev_status in ("processed", "skipped_excluded", "skipped_transfer", "notified_reminder"):
                        continue
                    if prev_status in ("failed", "needs_password", "checksum_mismatch") and not args.reprocess_failed:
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
                    "subject": md.subject,
                })

            ordered = sort_sources_for_processing(candidates)
            existing = repo.get_existing_expenses(since_date="2025-01-01")

            for item in ordered:
                mid = item["mid"]
                parser_id = item["parser_id"]
                src_base = {
                    "channel": "gmail",
                    "owner": owner_cfg.owner,
                    "external_id": mid,
                    "attachment_index": 0,
                    "content_hash": None,
                    "parser_id": parser_id,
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

                if parser_id not in PHASE1_PARSERS:
                    continue

                try:
                    html_body, attachments = client.get_full_message(mid)
                    att_bytes: bytes | None = None
                    if parser_id == "mof_einvoice":
                        target_att = next((a for a in attachments if a.filename.lower().endswith((".csv", ".txt"))), attachments[0] if attachments else None)
                        if target_att:
                            att_bytes = client.download_attachment(mid, target_att.attachment_id)
                    elif parser_id in PARSER_PASSWORD_ROLE:
                        target_att = next((a for a in attachments if a.filename.lower().endswith(".pdf") and "paymentslip" not in a.filename.lower()), None)
                        if target_att:
                            att_bytes = client.download_attachment(mid, target_att.attachment_id)

                    if att_bytes:
                        src_base["content_hash"] = hashlib.sha256(att_bytes).hexdigest()

                    parsed = _parse_gmail_item(
                        parser_id=parser_id,
                        owner_cfg=owner_cfg,
                        html_body=html_body,
                        attachment_bytes=att_bytes,
                    )

                    if parsed.checksum_ok is False and not args.allow_checksum_mismatch:
                        had_partial_failure = True
                        health["failures"].append({"owner": owner_cfg.owner, "parser_id": parser_id, "error": "checksum_mismatch"})
                        if not args.dry_run:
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
                        continue

                    kept, skipped = filter_non_expenses(parsed.transactions, accounts)
                    if not kept and skipped:
                        if not args.dry_run:
                            repo.ingest_source_batch(
                                {
                                    **src_base,
                                    "status": "skipped_transfer",
                                    "parsed_count": len(parsed.transactions),
                                    "checksum_ok": parsed.checksum_ok,
                                    "checksum_details": [c.to_dict() for c in parsed.checksums],
                                },
                                [],
                                [],
                            )
                        continue

                    plan = reconcile_source(
                        parser_id=parser_id,
                        owner=owner_cfg.owner,
                        period_or_ext=parsed.statement_period or mid,
                        transactions=kept,
                        existing_expenses=existing,
                        rules=rules,
                    )
                    classified_inserts = classify_transactions(
                        plan.inserts,
                        rules=rules,
                        categories=categories,
                        goals=goals,
                        recent_reviewed=recent_reviewed,
                        use_llm=use_llm,
                        gemini_api_key=gemini_key,
                    )

                    # Re-classify unreviewed expenses enriched with e-invoice line items
                    existing_by_id = {e.id: e for e in existing}
                    enriched_reconciles = list(plan.reconciles)
                    reclass_targets: list[tuple[int, dict[str, Any]]] = []
                    for r_idx, rec_item in enumerate(enriched_reconciles):
                        patch_items = (rec_item.get("metadata_patch") or {}).get("items") or []
                        target_exp = existing_by_id.get(str(rec_item.get("target_expense_id") or ""))
                        if patch_items and target_exp and not target_exp.is_reviewed:
                            reclass_targets.append((r_idx, {
                                "date": target_exp.date,
                                "store_name": target_exp.store_name,
                                "amount": float(target_exp.amount),
                                "currency": "TWD",
                                "paid_by": target_exp.paid_by,
                                "metadata": {**target_exp.metadata, "items": patch_items},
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
                        )
                        for (r_idx, _), new_cls in zip(reclass_targets, reclassified):
                            if new_cls.get("category_id"):
                                enriched_reconciles[r_idx] = {
                                    **enriched_reconciles[r_idx],
                                    "suggested_category_id": new_cls["category_id"],
                                }

                    if args.dry_run:
                        print(
                            f"[DRY-RUN] {owner_cfg.owner} {parser_id} ({item['subject'][:35]}): "
                            f"parsed={len(parsed.transactions)}, kept={len(kept)}, skipped_xfer={len(skipped)}, "
                            f"inserts={len(classified_inserts)}, reconciles={len(enriched_reconciles)}, checksum_ok={parsed.checksum_ok}"
                        )
                    else:
                        res = repo.ingest_source_batch(
                            {
                                **src_base,
                                "status": "processed",
                                "parsed_count": len(parsed.transactions),
                                "checksum_ok": parsed.checksum_ok,
                                "checksum_details": [c.to_dict() for c in parsed.checksums],
                            },
                            classified_inserts,
                            enriched_reconciles,
                        )
                        ins = int(res.get("inserted") or 0)
                        rec = int(res.get("reconciled") or 0)
                        health["sources_processed"] += 1
                        health["expenses_inserted"] += ins
                        health["expenses_reconciled"] += rec
                        if parser_id.endswith("_stmt") and ins > 0:
                            had_stmt_insert = True
                        # Refresh in-memory existing snapshot for subsequent sources in same run
                        existing = repo.get_existing_expenses(since_date="2025-01-01")

                except KeychainLockedError:
                    # Transient: do NOT persist needs_password so next unlocked run retries automatically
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

        if not args.dry_run:
            health["status"] = "partial_failure" if had_partial_failure else "ok"
            write_health(health)
            if had_stmt_insert and health["expenses_inserted"] > 0:
                notify_macos("Finance Ingest 入帳完成", f"已匯入 {health['expenses_inserted']} 筆新消費至待確認清單")

        return 1 if had_partial_failure else 0
    finally:
        if repo:
            repo.close()
        lock_ctx.__exit__(None, None, None)


def cmd_status(args: argparse.Namespace) -> int:
    _load_configs()
    repo = _make_repo(args.schema)
    try:
        rows = repo.get_recent_sources(limit=30)
        print(json.dumps(rows, ensure_ascii=False, indent=2))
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finance-ingest")
    sub = p.add_subparsers(dest="command", required=True)

    p_kc = sub.add_parser("setup-keychain", help="Store secrets/PDF passwords in macOS Keychain")
    p_kc.add_argument("--owner", choices=["system", "kigo", "py"], required=True)
    p_kc.set_defaults(func=cmd_setup_keychain)

    p_audit = sub.add_parser("audit-gmail", help="Read-only Gmail audit of bank senders and routes")
    p_audit.add_argument("--owner", choices=["all", "kigo", "py"], default="all")
    p_audit.add_argument("--days", type=int, default=65)
    p_audit.set_defaults(func=cmd_audit_gmail)

    p_run = sub.add_parser("run", help="Fetch, parse, reconcile, classify, and upsert transactions")
    p_run.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_run.add_argument("--owner", choices=["all", "kigo", "py"], default="all")
    p_run.add_argument("--since", type=str, default=None, help="ISO YYYY-MM-DD override")
    p_run.add_argument("--lookback-days", type=int, default=14)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--with-llm", action="store_true")
    p_run.add_argument("--reprocess-failed", action="store_true")
    p_run.add_argument("--source-id", type=str, default=None)
    p_run.add_argument("--allow-checksum-mismatch", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_st = sub.add_parser("status", help="Show recent ingestion_sources status")
    p_st.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_st.set_defaults(func=cmd_status)

    p_rep = sub.add_parser("replay", help="Roll back unreviewed rows for a source and mark for reprocess")
    p_rep.add_argument("--schema", choices=["dev", "public"], default="dev")
    p_rep.add_argument("--source-id", type=str, required=True)
    p_rep.set_defaults(func=cmd_replay)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
