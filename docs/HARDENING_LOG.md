# Hardening Log

This log records baseline evidence, implementation changes, and residual risks in phase order.

## Phase 0 — Baseline

**Date:** 27 November 2026
**Status:** Baseline captured; end-to-end checks are not green.

- Created an ignored local `.env` from `.env.example`, binding PostgreSQL and Redis to loopback, and installed the development/analytics/API extras in a Python 3.12 `.venv`.
- `docker compose up -d`: PostgreSQL 16 healthy; Redis 7 healthy; `staging` and `marts` schemas initialized.
- `.venv/bin/pytest -q`: 26 passed, 1 failed. The stale-CPI test expects a 10-day-old period to be stale while the source SLA is 720 hours.
- `.venv/bin/ruff check . --statistics`: 93 findings (66 marked auto-fixable).
- `dbt deps`: passed. `dbt build` against an empty warehouse failed because `staging.economic_indicators` was absent.
- One-shot pipeline: `cbk_key_rates` landed successfully; CBK FX returned HTTP 404; KNBS CPI/GDP downloads failed TLS certificate verification in the host and container environments. TLS verification remains enabled.
- **Residual risk:** No complete live ingestion or dbt build has been verified. Re-run after the source endpoint and CA trust issues are resolved.

## Phase 1 — Warehouse schema references

**Date:** 27 November 2026
**Status:** Implemented and verified.

- Updated the API data and count queries and the manual index script to use `marts.fct_economic_indicators`.
- Added `tests/integration/test_api_postgres_schema.py`, which creates a PostgreSQL fact-table fixture and exercises the public `/indicators/top` endpoint using real SQL.
- Red/green evidence: the new test first failed with `relation "marts_marts.fct_economic_indicators" does not exist`; after the schema correction, `.venv/bin/pytest -q tests/integration/test_api_postgres_schema.py` passed (1 passed).
- `.venv/bin/dbt ls --select fct_economic_indicators --resource-type model --output json --profiles-dir .` resolved the model schema to `marts`.
- Executing `scripts/create_indexes.sql` against PostgreSQL created all three indexes successfully.
- `.venv/bin/ruff check tests/integration/test_api_postgres_schema.py --output-format concise`: passed. The existing API module still has Ruff findings; the full baseline was 93.
- Full suite after the change: 27 passed, 1 failed; the same baseline stale-CPI expectation remains the sole failure.
- `git diff --check`: passed.
- **Residual risk:** The integration test validates API SQL against a real PostgreSQL table with the dbt fact-table shape. A complete live dbt build remains blocked by Phase 0 source-ingestion failures.
