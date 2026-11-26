# KNBS-CBK Pipeline: Phase-by-Phase Implementation Roadmap

**Purpose:** Turn the repository audit into a sequenced implementation plan.
**Target:** A dependable, testable portfolio project that can be demonstrated locally and prepared for a controlled deployment.
**Priority key:** P0 = blocks correct operation; P1 = important correctness/reliability; P2 = readiness and polish.

## Recommended sequence

| Phase | Focus | Priority | Depends on |
|---|---|---:|---|
| 0 | Establish a reproducible baseline | P0 | — |
| 1 | Correct the warehouse schema references | P0 | Phase 0 |
| 2 | Repair API query, pagination, cache, and CSV behavior | P0 | Phase 1 |
| 3 | Make raw-data replay/backfill complete and observable | P1 | Phase 0 |
| 4 | Correct freshness and certify source semantics | P1 | Phases 0, 3 |
| 5 | Harden ingestion and deployment configuration | P1 | Phases 1–4 |
| 6 | Finish the portfolio-facing product and documentation | P2 | Phases 1–5 |

Phases 2 and 3 can be developed in parallel after the baseline, but both should be complete before calling the pipeline end-to-end reliable.

## Phase 0 — Establish a reproducible baseline

**Goal:** Know which checks pass before changing behavior.

### Work

- Create a local `.env` from [`.env.example`](../.env.example); keep it untracked and do not put real credentials in the example file.
- Install the project extras required for development, analytics, and the API.
- Run Ruff, pytest, and the existing Docker/PostgreSQL/dbt workflow.
- Record any baseline failures separately from failures introduced by later phases.
- Confirm that the documented local startup path works on the developer's operating system.

### Exit criteria

- The test and lint commands run in the developer environment.
- PostgreSQL starts, schemas initialize, and `dbt build` succeeds from a clean checkout.
- Existing failures are documented before implementation begins.

### Baseline run — 27 November 2026

**Status:** Baseline captured; end-to-end exit criteria are not met.

- Created an ignored local `.env` from the example and restricted its PostgreSQL/Redis host ports to `127.0.0.1`. Installed the project extras in a Python 3.12 `.venv`.
- PostgreSQL 16 and Redis 7 start and pass their health checks. The `staging` and `marts` schemas are created.
- `pytest -q`: **26 passed, 1 failed**. `test_stale_and_failed_source_triggers_alerts` expects a 10-day-old CPI period to be stale, but the configured CPI SLA is 720 hours (30 days). Align the test expectation with the intended freshness semantics in Phase 4.
- `ruff check .`: **93 findings**; 66 are marked auto-fixable. Review and fix them deliberately in a later implementation phase rather than applying a blanket formatter during baseline capture.
- `dbt deps` succeeds. Running `dbt build` against an empty warehouse fails because `staging.economic_indicators` has not been created/populated; the source freshness tests query that relation before the model graph can build.
- The one-shot pipeline fetches `cbk_key_rates`, but the configured CBK FX URL returns **HTTP 404**. KNBS CPI and GDP downloads fail certificate verification (`CERTIFICATE_VERIFY_FAILED`) both in the container and from the host in this environment. Keep TLS verification enabled; investigate the local CA/trust configuration separately from validating the KNBS endpoints.
- Because ingestion fails, the one-shot pipeline exits before transformation and dbt build. No live pipeline success is established.

## Phase 1 — Correct warehouse schema references

**Goal:** Ensure the API and manual index script query the schema that dbt actually creates.

**Status:** Completed 27 November 2026.

### Work

- Keep the intended `marts` schema consistent with the dbt profile and schema-generation macro.
- Update the API query in [`indicators.py`](../src/knbs_cbk_pipeline/api/routers/indicators.py) and index statements in [`create_indexes.sql`](../scripts/create_indexes.sql) to use the real schema.
- Add an integration test that builds or initializes the fact table in PostgreSQL and makes an API request against it. Avoid relying only on a fake engine that cannot verify SQL schema names.

### Exit criteria

- A clean dbt build creates `marts.fct_economic_indicators`.
- The API endpoint returns a successful response against that table.
- The index script executes against the same schema.

Verification and remaining baseline failures are recorded in [HARDENING_LOG.md](./HARDENING_LOG.md).

## Phase 2 — Repair API contracts and pagination

**Goal:** Make filtered responses stable and correct whether cached or uncached.

### Work

- Use a deterministic ordering based on the fact table's unique key, such as period, indicator code, and source ID. Ensure cursor payloads contain every ordering field.
- Include the page number in page-based cache keys, or disable page-based caching; ensure the cache key captures every parameter that changes the response.
- Reject malformed date filters, unsupported output formats, and invalid cursors with clear client errors rather than silently ignoring them.
- Remove the unused `limit` parameter or define and document how it relates to `page_size`.
- Generate CSV with Python's CSV writer so commas, quotes, and newlines are represented correctly.
- Test first/next pages, ties across sources, cache hits for distinct pages, invalid filters/cursors, CSV quoting, and ETag behavior.

### Exit criteria

- No rows are skipped or repeated while traversing all pages of a fixed result set.
- A cached page never returns data from another page.
- Invalid inputs receive an explicit 4xx response.
- CSV can be parsed back into the same row and column values as the JSON response.

## Phase 3 — Implement complete raw replay and backfill

**Goal:** Make the documented replay behavior match what the code does.

### Work

- Replace latest-artifact-only replay with an ordered list of raw artifacts for the selected source(s), ordered by validated sidecar fetch time.
- Define how to handle missing or malformed sidecars; do not silently substitute filesystem timestamps for a deterministic historical replay.
- Preserve idempotent warehouse loads and revision history when the same artifacts are replayed more than once.
- Make the backfill command return a non-zero process exit code if any artifact fails.
- Record artifact-level run status and include enough context to identify the failed source file.

### Exit criteria

- A test with multiple raw artifacts proves all artifacts are processed in chronological order.
- Repeating a backfill does not create duplicate current rows or duplicate revisions.
- A failed artifact is visible and causes the command to fail for automation.

## Phase 4 — Correct freshness and certify source semantics

**Goal:** Separate “is this dataset current?” from “when was this observation measured?”

### Work

- Calculate ingestion freshness from successful fetch/load timestamps and configured source SLAs, not only the observation's `period_date`.
- Keep observation recency as a separate metric; account for each source's publication cadence and known release delays.
- Verify the CPI and GDP parsers against current official KNBS workbook layouts, including period interpretation, units, CPI base metadata, and revisions.
- Confirm the Frankfurter CBK-provider series against CBK's official historical rates and label the third-party source clearly. Do not present provisional values or units as certified.
- Add representative real-source fixtures, with provenance and redistribution terms checked, alongside synthetic parser tests.

### Exit criteria

- A recently loaded monthly report is not marked stale merely because its observation period began earlier.
- A genuinely failed or overdue ingestion is detected from run timestamps.
- Parser tests demonstrate correct period, value, and unit mappings for verified source examples.
- Source limitations and definitions are documented in the data dictionary.

## Phase 5 — Harden ingestion and deployment

**Goal:** Make resource limits and configuration effective, not just documented.

### Work

- Stream HTTP responses and enforce `max_download_bytes` while reading; do not buffer an unbounded response before checking its size.
- Retry transient network/server failures, but do not repeatedly retry permanent client errors such as 404.
- Validate source registry entries at startup, including required fields, supported formats, and IDs.
- Keep local-only defaults in the example configuration. For any public deployment, require explicit database credentials, a strong cursor secret, and an intentional API access/rate-limit policy.
- Restrict published service ports to the intended interface and document which services are safe to expose.
- Consider persistent run metadata and log retention if the project moves beyond local demonstration.

### Exit criteria

- Oversized responses stop before being fully buffered or written to disk.
- Transient/permanent HTTP failures follow distinct retry behavior.
- Invalid source configuration fails early with a useful error.
- A deployment cannot accidentally use the documented demo credentials/secrets as production values.

## Phase 6 — Finish the portfolio-facing product

**Goal:** Make the engineering work easy for a reviewer to run, inspect, and understand.

### Work

- Add a small dashboard or documented API demo that consumes the dbt marts.
- Provide one clean-checkout quick start, including Linux/macOS commands as well as the existing PowerShell path.
- Update the architecture diagram, data dictionary, and runbook to match the implemented behavior.
- Include a short demo dataset/output, representative test results, a source-provenance explanation, and known limitations.
- Run the complete CI workflow after all changes and include its result in the project README.

### Exit criteria

- A reviewer can clone the repository, follow the quick start, run tests, and see an example output without undocumented setup.
- Documentation reflects actual code and current source caveats.
- CI passes from a clean environment.

## Definition of done

The project is ready to present as a complete portfolio flagship when:

1. The API works against the dbt-created warehouse and pagination is demonstrably correct.
2. Historical replay processes all intended artifacts and fails visibly when it cannot.
3. Source freshness and metric definitions are accurate and documented.
4. KNBS/CBK parsing is validated against attributable source examples.
5. Tests, lint, and dbt checks pass, and local deployment instructions work from a clean checkout.
6. Demo configuration is clearly local-only and no real credentials or private financial data are committed.
