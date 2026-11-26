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

## Work item 4.2 — Cache correctness and invalidation

**Date:** 27 November 2026
**Status:** Implemented; runtime DAG import remains unverified because Airflow is not installed in the development environment.

- Red/green evidence: the cache regression initially returned page 1's `2026-02-02` row for a page-2 request whose expected row was `2026-02-01`. The same test also failed when a repeated cached request was prevented from opening a database connection, confirming the lookup previously occurred too late.
- Cache keys now include normalized filters, ordering, page or cursor, page size, format, request path, FastAPI application version, and Redis data-version token. Cache lookup occurs before engine creation and count/data SQL. Redis `indicators:data_version` increments after successful `dbt build`; the loader no longer imports API code or invalidates cache entries. Prefix scans and the drain script were removed.
- Strong quoted ETags now support comma-separated values, weak validators, and `*` on cache hits and misses. Responses include `Cache-Control` and `Vary`; cache TTL is validated/configurable through `KCP_CACHE_TTL` and documented in `.env.example`.
- Redis read/cache failures are logged and bypass caching so the API serves from PostgreSQL; data-version bump failures are surfaced to the Airflow task. Tests exercise cache-page isolation, early cache hits, 304 responses on hit/miss, version bump invalidation, configurable TTL application, and Redis outage fallback.
- `.venv/bin/pytest -q tests/integration/test_api_cache.py tests/integration/test_indicators_pagination.py tests/integration/test_api_postgres_schema.py tests/unit/test_loader.py tests/unit/test_loader_revision_history.py`: 15 passed.
- `.venv/bin/ruff check src/knbs_cbk_pipeline/api/cache.py tests/integration/test_api_cache.py config/settings.py --output-format concise`: passed. `py_compile` and `git diff --check`: passed.
- Full suite: `.venv/bin/pytest -q` reported 37 passed and 1 failed. The sole failure remains the pre-existing stale-CPI SLA assertion documented above.
- Airflow was not installed in `.venv`; the DAG module passes Python syntax compilation, but its runtime task graph could not be imported/tested here.
- **Residual risk:** CSV responses remain streaming and uncached; their response/ETag behavior is part of the later CSV/API product-quality work item. Cache invalidation now depends on Airflow completing the post-dbt version-bump task.

## Work item 4.3 — Database engine lifecycle

**Date:** 27 November 2026
**Status:** Implemented and verified.

- Red evidence: before the fix, 50 uncached API requests created 50 SQLAlchemy engines; a separate startup assertion also confirmed the API did not initialize an engine through a lifespan.
- The FastAPI lifespan now creates one API-specific engine, injects it through `get_api_engine`, and disposes it at shutdown. The pipeline has a separate cached default engine and disposes cached pipeline engines at process exit. PostgreSQL engine creation sets pool size, overflow, recycle, timeout, statement timeout, and application name explicitly; SQLite test engines retain compatible defaults.
- Added pool and statement-timeout settings to `config/settings.py` and `.env.example`.
- `.venv/bin/pytest -q tests/integration/test_api_engine_lifecycle.py`: passed (1 passed), including 50 uncached PostgreSQL-backed requests, one engine created at startup, bounded pool configuration, PostgreSQL connection settings, pipeline engine reuse, and pool disposal at shutdown.
- API integration clients were updated to enter the lifespan context. Combined API/cache/pagination/schema/loader checks passed (16 passed). Full suite: 38 passed and the same unrelated stale-CPI SLA assertion failed.
- `.venv/bin/ruff check src/knbs_cbk_pipeline/api/database.py src/knbs_cbk_pipeline/api/app.py tests/integration/test_api_engine_lifecycle.py config/settings.py --output-format concise`: passed. `py_compile` and `git diff --check`: passed.
- **Residual risk:** The process-exit hook for pipeline engines is registered but not directly exercised by a subprocess test. Existing pipeline callers still use the cached default URL; explicit database URLs remain uncached to preserve isolated test/database behavior.
