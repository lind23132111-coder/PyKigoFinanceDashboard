# Documentation Index (`docs/`)

Architecture specifications, drift audits, and postmortem governance records for **PyKigoFinanceDashboard** (maintained under the Elephant-Goldfish Model — EGM).

## Designs (`docs/designs/`)

| Document | Status | Scope |
| :--- | :--- | :--- |
| [auto-bookkeeping-pipeline.md](designs/auto-bookkeeping-pipeline.md) | v2 (2026-12-11, see Drift Report for v3–v5.3 delta) | Local-first automated bookkeeping pipeline (`finance-ingest`), Gmail/iCloud/recurring ingestion, bidirectional reconciliation, Supabase RPC architecture |

## Audits & Governance (`docs/audits/`)

| Document | Date | Scope |
| :--- | :--- | :--- |
| [2026-reconciliation.md](audits/2026-reconciliation.md) | 2026-12-14 | Anonymized technical postmortem of the `2026-04-01` AA/automation cutover architecture and 6 ingestion pipeline root-cause fixes |
| [egm-drift-report-2026-12-14.md](audits/egm-drift-report-2026-12-14.md) | 2026-12-14 | Fresh-context Goldfish drift audit (`egm-codebase-details`) comparing `docs/designs/auto-bookkeeping-pipeline.md` against the live as-built codebase (`src/`, `ingest/`, `supabase/`) |

## Related Architecture Docs

- Root Overview: [README.md](../README.md)
- Web Application (`src/`): [src/README.md](../src/README.md)
- Local Ingestion CLI (`ingest/`): [ingest/README.md](../ingest/README.md)
- Database Migrations & RPCs (`supabase/`): [supabase/README.md](../supabase/README.md)
