"""Supabase PostgREST repository supporting dev/public schema switching and atomic RPC ingestion."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
import httpx

from finance_ingest.reconciler import ExistingExpense


class SupabaseRepo:
    def __init__(self, url: str, service_role_key: str, schema: str = "dev"):
        self.base_url = url.rstrip("/") + "/rest/v1"
        self.schema = schema
        self._headers = {
            "apikey": service_role_key,
            "Accept-Profile": schema,
            "Content-Profile": schema,
            "Content-Type": "application/json",
        }
        # Legacy JWT service_role keys (eyJ...) require Authorization: Bearer;
        # new Supabase sb_secret_... keys authenticate via apikey header alone.
        if not service_role_key.startswith("sb_secret_"):
            self._headers["Authorization"] = f"Bearer {service_role_key}"
        self._client = httpx.Client(headers=self._headers, timeout=30.0)

    def close(self) -> None:
        self._client.close()

    def _get_all(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        page_size = 1000
        while True:
            headers = {"Range": f"{offset}-{offset + page_size - 1}"}
            r = self._client.get(f"{self.base_url}/{path}", params=params, headers=headers)
            r.raise_for_status()
            chunk = r.json()
            if not chunk:
                break
            rows.extend(chunk)
            if len(chunk) < page_size:
                break
            offset += page_size
        return rows

    def get_processed_source_keys(self, owner: str) -> dict[tuple[str, str, int], str]:
        """Return {(channel, external_id, attachment_index): status} for owner."""
        rows = self._get_all(
            "ingestion_sources",
            {
                "select": "channel,external_id,attachment_index,status",
                "owner": f"eq.{owner}",
            },
        )
        return {
            (str(r["channel"]), str(r["external_id"]), int(r.get("attachment_index") or 0)): str(r["status"])
            for r in rows
        }

    def get_skipped_transfer_refs(self, owner: str) -> dict[tuple[str, str, int], int]:
        """Return {(bank, date, amount_cents): count} for filtered bank transfers (used to dedup sc_bank_stmt)."""
        rows = self._get_all(
            "ingestion_sources",
            {
                "select": "checksum_details",
                "owner": f"eq.{owner}",
                "status": "in.(skipped_transfer,processed)",
            },
        )
        counts: dict[tuple[str, str, int], int] = {}
        for r in rows:
            details = r.get("checksum_details") or []
            if not isinstance(details, list):
                continue
            for d in details:
                if isinstance(d, dict) and d.get("kind") == "skipped_transfer_ref":
                    bank = str(d.get("bank") or "")
                    dt = str(d.get("date") or "")
                    amt = Decimal(str(d.get("amount") or 0))
                    cents = int((amt * Decimal("100")).quantize(Decimal("1")))
                    if bank and dt and cents > 0:
                        k = (bank, dt, cents)
                        counts[k] = counts.get(k, 0) + 1
        return counts

    def get_processed_content_hashes(self, owner: str) -> dict[str, str]:
        """Return {content_hash: external_id} for completed local_folder files only."""
        rows = self._get_all(
            "ingestion_sources",
            {
                "select": "channel,external_id,content_hash,status",
                "channel": "eq.local_folder",
                "owner": f"eq.{owner}",
                "status": "in.(processed,skipped_transfer)",
            },
        )
        return {
            str(r["content_hash"]): str(r["external_id"])
            for r in rows
            if r.get("channel") in (None, "local_folder")
            and r.get("status") in ("processed", "skipped_transfer")
            and str(r.get("content_hash") or "").strip()
        }

    def get_dynamic_since_date(self, channel: str, owner: str, default_lookback_days: int = 14) -> str:
        """Compute min(now - default_lookback, last_ok - 7d) capped at 90 days."""
        now = datetime.now(timezone.utc)
        default_since = now - timedelta(days=default_lookback_days)
        cap_since = now - timedelta(days=90)

        r = self._client.get(
            f"{self.base_url}/ingestion_sources",
            params={
                "select": "source_date",
                "channel": f"eq.{channel}",
                "owner": f"eq.{owner}",
                "status": "eq.processed",
                "order": "source_date.desc.nullslast",
                "limit": "1",
            },
        )
        r.raise_for_status()
        rows = r.json()
        if rows and rows[0].get("source_date"):
            last_ok = datetime.fromisoformat(str(rows[0]["source_date"]).replace("Z", "+00:00"))
            candidate = min(default_since, last_ok - timedelta(days=7))
            chosen = max(candidate, cap_since)
            return chosen.strftime("%Y-%m-%d")
        return default_since.strftime("%Y-%m-%d")

    def get_existing_expenses(self, since_date: str) -> list[ExistingExpense]:
        rows = self._get_all(
            "expenses",
            {
                "select": "id,date,store_name,amount,paid_by,paid_for,is_reviewed,is_duplicate,einvoice_id,reconciliation_status,metadata",
                "is_dismissed": "eq.false",
                "date": f"gte.{since_date}",
            },
        )
        return [
            ExistingExpense(
                id=str(r["id"]),
                date=str(r["date"]),
                store_name=str(r["store_name"]),
                amount=Decimal(str(r["amount"])),
                paid_by=str(r["paid_by"]),
                is_reviewed=bool(r.get("is_reviewed")),
                einvoice_id=r.get("einvoice_id"),
                reconciliation_status=str(r.get("reconciliation_status") or "none"),
                metadata=r.get("metadata") or {},
                paid_for=str(r.get("paid_for") or "Both"),
                is_duplicate=bool(r.get("is_duplicate")),
            )
            for r in rows
        ]

    def get_known_einvoice_ids(self) -> set[str]:
        """Return all non-null einvoice_id values in expenses (including dismissed rows) to prevent unique conflicts."""
        rows = self._get_all(
            "expenses",
            {
                "select": "einvoice_id",
                "einvoice_id": "not.is.null",
            },
        )
        return {str(r["einvoice_id"]) for r in rows if r.get("einvoice_id")}

    def get_categories(self) -> list[dict[str, Any]]:
        return self._get_all("expense_categories", {"select": "id,name"})

    def get_goals(self) -> list[dict[str, Any]]:
        return self._get_all("goals", {"select": "id,name"})

    def get_recent_reviewed_expenses(self, days: int = 180) -> list[dict[str, Any]]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        return self._get_all(
            "expenses",
            {
                "select": "store_name,category_id,paid_for,goal_id",
                "is_reviewed": "eq.true",
                "is_dismissed": "eq.false",
                "date": f"gte.{since}",
                "order": "date.desc",
            },
        )

    def ingest_source_batch(
        self,
        source_payload: dict[str, Any],
        inserts: list[dict[str, Any]],
        reconciles: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Execute atomic ingest_source_batch() RPC inside a single PostgreSQL transaction."""
        r = self._client.post(
            f"{self.base_url}/rpc/ingest_source_batch",
            json={
                "p_source": source_payload,
                "p_inserts": inserts,
                "p_reconciles": reconciles,
            },
        )
        r.raise_for_status()
        return r.json()

    def get_existing_settlements(self) -> list[dict[str, Any]]:
        """Fetch existing settlements for couple-transfer deduplication."""
        try:
            return self._get_all(
                "settlements",
                {
                    "select": "id,settlement_date,amount,payer,payee,project_label,goal_id,notes,source_fingerprint",
                    "order": "settlement_date.asc",
                },
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400:
                # Backwards-compatible fallback before source_fingerprint migration is applied
                return self._get_all(
                    "settlements",
                    {
                        "select": "id,settlement_date,amount,payer,payee,project_label,goal_id,notes",
                        "order": "settlement_date.asc",
                    },
                )
            raise

    def upsert_couple_settlement(self, payload: dict[str, Any]) -> bool:
        """Idempotently insert a couple-to-couple transfer into settlements. Returns True if newly inserted."""
        headers = {**self._headers, "Prefer": "resolution=ignore-duplicates,return=representation"}
        r = self._client.post(
            f"{self.base_url}/settlements",
            params={"on_conflict": "source_fingerprint"},
            headers=headers,
            json=payload,
        )
        r.raise_for_status()
        inserted_rows = r.json()
        return isinstance(inserted_rows, list) and len(inserted_rows) > 0

    def get_source_by_id(self, source_id: str) -> dict[str, Any] | None:
        r = self._client.get(
            f"{self.base_url}/ingestion_sources",
            params={"select": "*", "id": f"eq.{source_id}", "limit": "1"},
        )
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    def get_recent_sources(self, limit: int = 50) -> list[dict[str, Any]]:
        r = self._client.get(
            f"{self.base_url}/ingestion_sources",
            params={
                "select": "id,channel,owner,parser_id,status,parsed_count,inserted_count,reconciled_count,checksum_ok,error_message,processed_at,subject_or_filename",
                "order": "processed_at.desc",
                "limit": str(limit),
            },
        )
        r.raise_for_status()
        return r.json()

    def get_status_summary(self, days: int = 30) -> dict[str, Any]:
        """Return 30-day status counts, per-(channel, owner) watermarks, and PII-sanitized anomalies."""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = self._get_all(
            "ingestion_sources",
            {
                "select": "id,channel,owner,parser_id,status,source_date,processed_at,parsed_count,inserted_count,reconciled_count,checksum_ok",
                "processed_at": f"gte.{since}",
                "order": "processed_at.desc",
            },
        )
        counts_by_status: dict[str, int] = {}
        watermarks: dict[str, str] = {}
        anomalies: list[dict[str, Any]] = []
        anomaly_statuses = {"needs_password", "checksum_mismatch", "failed", "notified_reminder"}

        for r in rows:
            st = str(r.get("status") or "unknown")
            counts_by_status[st] = counts_by_status.get(st, 0) + 1
            ch = str(r.get("channel") or "gmail")
            ow = str(r.get("owner") or "")
            if st == "processed" and ow:
                wm_key = f"{ch}:{ow}"
                ts = str(r.get("source_date") or r.get("processed_at") or "")
                if ts and (wm_key not in watermarks or ts > watermarks[wm_key]):
                    watermarks[wm_key] = ts
            if st in anomaly_statuses and len(anomalies) < 20:
                anomalies.append({
                    "id": str(r.get("id") or ""),
                    "channel": ch,
                    "owner": ow,
                    "parser_id": str(r.get("parser_id") or ""),
                    "status": st,
                    "source_date": r.get("source_date"),
                    "processed_at": r.get("processed_at"),
                })

        return {
            "days": days,
            "total_sources": len(rows),
            "counts_by_status": counts_by_status,
            "watermarks": watermarks,
            "anomalies": anomalies,
        }

    def replay_source_rollback_unreviewed(self, source_id: str) -> int:
        """Delete ONLY unreviewed expenses linked to source_id and mark source failed for rerun."""
        links = self._get_all(
            "expense_source_links",
            {"select": "expense_id", "source_id": f"eq.{source_id}"},
        )
        exp_ids = list({str(l["expense_id"]) for l in links})
        deleted = 0
        for eid in exp_ids:
            r = self._client.delete(
                f"{self.base_url}/expenses",
                params={"id": f"eq.{eid}", "is_reviewed": "eq.false"},
                headers={"Prefer": "return=representation"},
            )
            r.raise_for_status()
            deleted += len(r.json() or [])

        self._client.patch(
            f"{self.base_url}/ingestion_sources",
            params={"id": f"eq.{source_id}"},
            json={"status": "failed", "error_message": "Marked for replay"},
        ).raise_for_status()
        return deleted

    def get_recurring_bills(self) -> list[dict[str, Any]]:
        """Fetch all recurring_bills rows for non-destructive merge."""
        return self._get_all("recurring_bills", {"select": "*"})

    def upsert_recurring_bills(self, payloads: list[dict[str, Any]]) -> int:
        """Upsert detected recurring bills idempotently on fingerprint."""
        if not payloads:
            return 0
        r = self._client.post(
            f"{self.base_url}/recurring_bills",
            params={"on_conflict": "fingerprint"},
            headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json=payloads,
        )
        r.raise_for_status()
        return len(r.json() or [])

    def get_classification_rules(self) -> list[dict[str, Any]]:
        """Fetch all classification_rules ordered by priority."""
        try:
            return self._get_all(
                "classification_rules",
                {"select": "*", "order": "priority.asc,created_at.asc"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 404):
                return []
            raise

    def insert_classification_rules_ignore_existing(self, payloads: list[dict[str, Any]]) -> int:
        """Insert new classification rules idempotently without overwriting user edits."""
        if not payloads:
            return 0
        r = self._client.post(
            f"{self.base_url}/classification_rules",
            params={"on_conflict": "rule_key"},
            headers={"Prefer": "resolution=ignore-duplicates,return=representation"},
            json=payloads,
        )
        r.raise_for_status()
        return len(r.json() or [])

    def get_unreviewed_automated_expenses(self) -> list[dict[str, Any]]:
        """Fetch all active unreviewed automated expenses for retroactive rule evaluation."""
        return self._get_all(
            "expenses",
            {
                "select": "id,date,store_name,amount,currency,category_id,project_label,goal_id,paid_by,paid_for,is_reviewed,is_automated,is_duplicate,is_dismissed,metadata",
                "is_automated": "eq.true",
                "is_reviewed": "eq.false",
                "is_dismissed": "eq.false",
                "order": "date.desc",
            },
        )

    def get_human_reviewed_expenses(self) -> list[dict[str, Any]]:
        """Fetch all reviewed active expenses for 2x consecutive rule learning."""
        return self._get_all(
            "expenses",
            {
                "select": "id,date,store_name,amount,category_id,paid_by,paid_for,is_reviewed,is_dismissed,metadata,created_at",
                "is_reviewed": "eq.true",
                "is_dismissed": "eq.false",
                "order": "date.asc",
            },
        )

    def patch_expense_fields(self, expense_id: str, patch: dict[str, Any]) -> None:
        """Patch classification / auto-lock fields on a single unreviewed expense."""
        r = self._client.patch(
            f"{self.base_url}/expenses",
            params={"id": f"eq.{expense_id}", "is_reviewed": "eq.false"},
            json=patch,
        )
        r.raise_for_status()
