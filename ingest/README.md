# `finance-ingest` — Local Automated Bookkeeping Pipeline

Local-first automated bookkeeping ingestion CLI for **PyKigoFinanceDashboard**. Fetches read-only Gmail bank notifications/statements/MOF e-invoices, scans local iCloud Drive PDFs, evaluates scheduled recurring rules, reconciles bidirectionally, classifies via deterministic rules + de-identified Gemini batching, and upserts atomically into Supabase (`dev` or `public` schema).

---

## Security & Zero-PII Boundaries

- **`gws` Read-Only OAuth**: Dual profiles (`gws-kigo`, `gws-py`) MUST be configured with `gmail.readonly` scope only. No Google Drive API write/move operations.
- **In-Memory PDF Decryption**: PDF passwords and API secrets live in macOS Keychain (service `com.kigochen.finance-ingest`) accessed via Python `keyring` (`Security.framework`). Passwords are never passed as CLI arguments, committed to Git, or written to disk; PDFs are decrypted strictly in memory (`io.BytesIO`).
- **Zero Raw Content to LLM**: Raw bank PDFs, raw CSVs, unknown-format local PDFs, full account numbers, and national IDs are **never** sent to Gemini LLM. Only minimal de-identified fields (`tx_id`, `date`, `store_name`, `amount`, `currency`, `paid_by`, `source_hint`, `items`) are transmitted when `--with-llm` / normal mode is active.
- **Explicit Exclusions**: Telecom/water/electricity e-bills (`cht.com.tw`, `taipower.com.tw`, `water.gov.tw`), securities statements, and single-platform invoices (`noreply@uberegui.com`) are excluded (`skipped_excluded`).
- **Conservative Auto-Lock & Human Review Gate**: AI/Gemini predictions, refunds (`<= 0`), duplicates, opaque bank debits, and charges above `NT$3,000` (except cap-exempt utilities/housing or confirmed recurring bills within `1.5x`) always land with `is_reviewed = false` for human confirmation in `/expenses`. Only deterministic rule matches passing all V5 conservative guards may auto-lock (`is_reviewed = true`).
- **Automation Cutover (`2026-04-01`)**: Transactions earlier than `--cutover-date` (default `2026-04-01`, matching the couple's manual Q1 2026 settlement boundary) are automatically skipped (`skipped_excluded`) unless overridden.

---

## Setup

### 1. Virtual Environment & Package Install

```bash
cd ingest
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### 2. Local Configuration (`accounts.yaml` & `rules.yaml`)

1. Copy the template to create your gitignored local account config:
   ```bash
   cp config/accounts.example.yaml config/accounts.yaml
   ```
   Fill in `own_accounts` (`bank_code`, `last4`, optional `prefix`, optional `role: "mortgage"` for shared mortgage accounts that represent real housing outflows rather than internal transfers), `masked_names`, `gws_config_dir`, and `local_inbox_dir` for each owner (`Kigo`, `PY`). Never commit `config/accounts.yaml`.
2. Review `config/rules.yaml`:
   - `store_aliases`, `multi_category_merchants`, `classification_rules`
   - `recurring_rules`: `ctbc_mortgage` ships disabled (`enabled: false`, `amount: 0`) until actual mortgage parameters are filled in.

### 3. macOS Keychain Secrets

Run interactive Keychain setup (secrets are read via hidden prompt, never echo/argv):

```bash
.venv/bin/finance-ingest setup-keychain --owner system
.venv/bin/finance-ingest setup-keychain --owner kigo
.venv/bin/finance-ingest setup-keychain --owner py
```

Keychain keys under service `com.kigochen.finance-ingest`:
- **System**: `supabase_url`, `supabase_service_role_key`, `gemini_api_key`
- **Kigo**: `kigo_id_upper`, `kigo_taishin_cc`, `kigo_dbs_cc`, `kigo_hsbc_stmt`
- **PY**: `py_id_upper`, `py_taishin_cc`, `py_hsbc_stmt`

> `supabase_url` and `supabase_service_role_key` are required because `ingestion_sources` and `expense_source_links` restrict access to `service_role` only.

---

## Supported Channels & Parsers

### Channel 1: `gmail`
- **Phase 1**: `mof_einvoice`, `sinopac_cc_instant` (TWD & FX), `sinopac_cc_stmt`, `sinopac_dawho_tx`, `sinopac_bank_stmt`, `hsbc_cc_instant` (Format A & Format B TWD; unconverted FX skipped safely), `hsbc_stmt`, `taishin_cc_stmt`, `sc_bank_stmt`, `sc_transfer_tx`.
- **Phase 2**: `dbs_cc_stmt` (`dbs_cc` pwd), `cathay_cc_stmt` (`id_upper`), `sc_cc_stmt` (`id_upper`), `taishin_bank_stmt` (`id_upper`), `taishin_richart_xls` (encrypted `.zip` -> `.xls`, `id_upper`), `landbank_bank_stmt` (`id_upper`), `sinopac_autodebit` (HTML `成功` only, excludes card-pay), `ctbc_mortgage` (HTML insurance debit events + rate/disbursement `notified_reminder`). Couple-to-couple transfers (`PY <-> Kigo`) are automatically distinguished from self-transfers and recorded idempotently into `settlements`.
- **Reminders**: Fubon web-captcha bill notice (`rs@cf.taipeifubon.com.tw`), Cathay consolidated checking notice, CTBC mortgage rate notices -> `notified_reminder`.

### Channel 2: `local_folder`
- Scans `local_inbox_dir` (e.g. `~/Library/Mobile Documents/com~apple~CloudDocs/Finance-Inbox/{Kigo,PY}/`) for `.pdf` / `.PDF` (APFS case-insensitive).
- Computes SHA-256 `content_hash` and skips duplicates already `processed`/`skipped_transfer` (`skipped_duplicate`), while never falsely skipping `needs_password`/`checksum_mismatch` rows on `--reprocess-failed`.
- Decrypts in memory trying `{owner}_id_upper`, `{owner}_hsbc_stmt`, or unencrypted PDFs; validates `is_fubon_cc_pdf_text()` (`fubon_cc_local`) or `is_hsbc_cc_pdf_text()` (`hsbc_cc_local`) with balance checksum verification. Unknown PDF formats fail immediately (`Unknown local PDF format (never sent to LLM)`) without calling Gemini.

### Channel 3: `recurring`
- Evaluates enabled `recurring_rules` (`amount > 0`) in `config/rules.yaml` up to today's date (clamping `day_of_month` for shorter months).
- Uses deterministic fingerprint `v1:recurring:{rule_id}:{owner}:{YYYY-MM}` and short-circuits classification without invoking Gemini.

---

## CLI Reference

```bash
# Audit Gmail senders & routing counts (read-only)
.venv/bin/finance-ingest audit-gmail --owner all --days 65

# Dry-run across all channels in dev schema (no DB writes, no health.json, no notifications, no LLM)
.venv/bin/finance-ingest run --schema dev --owner all --dry-run

# Run specific channel (all | gmail | local_folder | recurring)
.venv/bin/finance-ingest run --schema public --owner all --channel all

# Reprocess failed/needs_password/checksum_mismatch sources
.venv/bin/finance-ingest run --schema public --reprocess-failed

# Replay a single source UUID (supports gmail, local_folder, recurring)
.venv/bin/finance-ingest replay --schema public --source-id <UUID>
.venv/bin/finance-ingest run --schema public --source-id <UUID> [--allow-checksum-mismatch]

# Inspect health.json, 30-day counts, per-(channel, owner) watermarks, sanitized anomalies, pending PDFs
.venv/bin/finance-ingest status --schema public [--json]

# Detect fixed/recurring bills (monthly/bimonthly/quarterly/annual + cross-owner housing transfers)
.venv/bin/finance-ingest detect-recurring --schema public --owner all [--scan-gmail-months 12] [--dry-run]

# Seed/learn deterministic classification rules & conservatively auto-lock qualifying unreviewed expenses
.venv/bin/finance-ingest apply-rules --schema public --seed --learn [--dry-run]
```

### Exit Codes & `health.json`

Status file: `~/Library/Logs/finance-ingest/health.json`
Lock file: `~/Library/Caches/finance-ingest/ingest.lock`

| Condition | `health.json` `status` | Exit Code |
| :--- | :--- | :---: |
| Success | `ok` | `0` |
| Lock contention | `skipped_locked` | `0` |
| `gws` auth failed (`sources_processed == 0`) | `auth_error` | `1` |
| Partial source failure / `keychain_locked` | `partial_failure` | `1` |
| Unexpected fatal error | `fatal` | `2` |

`KeychainLockedError` (`-25308`) is treated as transient: `needs_password` is **not** written to `ingestion_sources`, so the next unlocked run retries automatically.

---

## `launchd` Scheduling (macOS)

Scripts live in `ingest/launchd/`:
- `com.kigochen.finance-ingest.plist.template` (runs twice daily at `09:00` and `21:00`)
- `install.sh`: renders `~/Library/LaunchAgents/com.kigochen.finance-ingest.plist`, validates with `plutil -lint`, creates log/cache directories, and **does not auto-load** into `launchctl` unless `--load` is explicitly passed.
- `status.sh`: checks `launchctl`, plist, lockfile, `health.json`, and runs `finance-ingest status`.

```bash
# Install plist (ready-to-enable, does not load)
./launchd/install.sh

# Enable later once Keychain & accounts.yaml are ready
./launchd/install.sh --load

# Check scheduler & pipeline health
./launchd/status.sh public
```

---

## Testing

```bash
cd ingest
.venv/bin/pytest -v
```

All tests use synthetic anonymized fixtures only.
