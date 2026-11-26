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

## Work item 4.1 — Keyset pagination

**Date:** 27 November 2026
**Status:** Implemented and verified.

- Replaced the fake-engine pagination test with PostgreSQL-backed coverage that seeds 250 rows, including ties on `(period_date, indicator_code)`, then walks every page for page sizes 1, 7, and 100. The expected result checks the complete descending order `(period_date, indicator_code, source_id)` with no gaps or duplicates.
- Red/green evidence: before the fix, all three page-size cases failed against the old cursor behavior. An additional edge-case test exposed that an explicitly empty cursor was silently treated as page one (200); it now fails closed. After the fixes, `.venv/bin/pytest -q tests/integration/test_indicators_pagination.py tests/integration/test_api_postgres_schema.py` passed (11 passed).
- Cursor ordering now uses the unique natural-key tuple `(period_date, indicator_code, source_id)` consistently for `ORDER BY` and the row-value predicate. Cursor payloads bind to normalized filters and page size; malformed, expired, and mismatched cursors return HTTP 400 problem details.
- Invalid date ranges/dates and unknown formats also return `application/problem+json` HTTP 400 responses. Tests cover filter/page-size cursor mismatch and expiration.
- Full suite: `.venv/bin/pytest -q` reported 36 passed and 1 failed. The sole failure is the existing `test_stale_and_failed_source_triggers_alerts`, which expects a 10-day-old CPI period to be stale despite the configured 720-hour SLA; unrelated to this work item.
- `.venv/bin/ruff check tests/integration/test_indicators_pagination.py`: passed after replacing `timezone.utc` with `datetime.UTC`. Ruff on the existing API router still reports pre-existing findings; no full-module cleanup was included in this work item.
- **Residual risk:** Pagination remains coupled to the existing count query and cache lookup order; these are addressed in work item 4.2, not this change.
