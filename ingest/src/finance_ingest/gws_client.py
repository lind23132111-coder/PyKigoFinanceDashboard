"""Throttled gws CLI subprocess client for dual-profile read-only Gmail access."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any


class GwsAuthError(RuntimeError):
    """Raised when gws OAuth token is expired, missing, or has insufficient scopes."""


@dataclass
class GmailAttachment:
    filename: str
    mime_type: str
    attachment_id: str


@dataclass
class GmailMetadata:
    message_id: str
    sender: str
    subject: str
    date_header: str
    internal_date_ms: int


class GwsGmailClient:
    """Calls local `/opt/homebrew/bin/gws` with isolated GOOGLE_WORKSPACE_CLI_CONFIG_DIR."""

    def __init__(self, config_dir: str, gws_bin: str | None = None, min_delay_sec: float = 0.15):
        self.config_dir = str(Path(config_dir).expanduser())
        self.gws_bin = gws_bin or shutil.which("gws") or "/opt/homebrew/bin/gws"
        self.min_delay_sec = min_delay_sec
        self._last_call = 0.0

    def _run_json(self, args: list[str], retries: int = 3) -> dict[str, Any]:
        env = os.environ.copy()
        env["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"] = self.config_dir

        for attempt in range(retries):
            elapsed = time.monotonic() - self._last_call
            if elapsed < self.min_delay_sec:
                time.sleep(self.min_delay_sec - elapsed)
            self._last_call = time.monotonic()

            proc = subprocess.run(
                [self.gws_bin, *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            out = proc.stdout or ""
            idx = out.find("{")
            if idx != -1:
                data = json.loads(out[idx:])
                if "error" not in data:
                    return data
                err = data["error"]
                code = err.get("code")
                reason = str(err.get("reason") or "")
                msg = str(err.get("message") or "")
                if code == 401 or "invalid_grant" in msg or "insufficientPermissions" in reason:
                    raise GwsAuthError(
                        f"gws auth error ({self.config_dir}): {code} {reason} {msg}. "
                        "If re-authenticated recently, remove stale token_cache.json."
                    )
                if code in (403, 429) or "rateLimitExceeded" in reason:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise RuntimeError(f"gws API error: {err}")

            if proc.returncode == 2:
                raise GwsAuthError(f"gws auth failed ({self.config_dir}): {proc.stderr[:200]}")
            time.sleep(2 ** attempt)

        raise RuntimeError(f"gws call failed after {retries} retries: {' '.join(args)}")

    def probe_profile(self) -> str:
        """Verify profile token works and return authenticated email address."""
        data = self._run_json(["gmail", "users", "getProfile", "--params", json.dumps({"userId": "me"})])
        return str(data.get("emailAddress") or "")

    def list_message_ids(self, query: str, max_results: int = 200) -> list[str]:
        """Paginated Gmail search returning message IDs."""
        mids: list[str] = []
        page_token: str | None = None
        while len(mids) < max_results:
            params: dict[str, Any] = {
                "userId": "me",
                "q": query,
                "maxResults": min(100, max_results - len(mids)),
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._run_json(["gmail", "users", "messages", "list", "--params", json.dumps(params)])
            for m in data.get("messages") or []:
                mids.append(str(m["id"]))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return mids

    def get_metadata(self, message_id: str) -> GmailMetadata:
        params = {
            "userId": "me",
            "id": message_id,
            "format": "metadata",
            "metadataHeaders": ["From", "Subject", "Date"],
        }
        data = self._run_json(["gmail", "users", "messages", "get", "--params", json.dumps(params)])
        hdrs = {h["name"].lower(): h["value"] for h in (data.get("payload", {}).get("headers") or [])}
        return GmailMetadata(
            message_id=message_id,
            sender=hdrs.get("from", ""),
            subject=hdrs.get("subject", ""),
            date_header=hdrs.get("date", ""),
            internal_date_ms=int(data.get("internalDate") or 0),
        )

    def get_full_message(self, message_id: str) -> tuple[str, list[GmailAttachment]]:
        """Return (best_html_or_text_body, attachments_list)."""
        params = {"userId": "me", "id": message_id, "format": "full"}
        data = self._run_json(["gmail", "users", "messages", "get", "--params", json.dumps(params)])
        payload = data.get("payload") or {}

        html_bodies: list[str] = []
        text_bodies: list[str] = []
        attachments: list[GmailAttachment] = []

        def walk(part: dict[str, Any]) -> None:
            mt = str(part.get("mimeType") or "")
            fn = str(part.get("filename") or "")
            body = part.get("body") or {}
            if fn and body.get("attachmentId"):
                attachments.append(GmailAttachment(
                    filename=fn,
                    mime_type=mt,
                    attachment_id=str(body["attachmentId"]),
                ))
            elif body.get("data") and mt in ("text/html", "text/plain"):
                raw_b64 = str(body["data"])
                decoded = base64.urlsafe_b64decode(raw_b64 + "==").decode("utf-8", errors="ignore")
                if mt == "text/html":
                    html_bodies.append(decoded)
                else:
                    text_bodies.append(decoded)
            for sp in part.get("parts") or []:
                walk(sp)

        walk(payload)
        best_body = "\n".join(html_bodies) if html_bodies else "\n".join(text_bodies)
        return best_body, attachments

    def download_attachment(self, message_id: str, attachment_id: str) -> bytes:
        params = {"userId": "me", "messageId": message_id, "id": attachment_id}
        data = self._run_json(["gmail", "users", "messages", "attachments", "get", "--params", json.dumps(params)])
        raw_b64 = str(data.get("data") or "")
        return base64.urlsafe_b64decode(raw_b64 + "==")
