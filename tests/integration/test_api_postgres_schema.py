from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from knbs_cbk_pipeline.api.app import app
from knbs_cbk_pipeline.warehouse.loaders.postgres_loader import get_engine


def test_indicators_api_reads_dbt_marts_schema() -> None:
    engine = get_engine()
    indicator_code = f"phase1_schema_smoke_{uuid4().hex}"

    with engine.begin() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS marts"))
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS marts.fct_economic_indicators (
                    indicator_period_key text NOT NULL,
                    indicator_code text NOT NULL,
                    indicator_name text NOT NULL,
                    indicator_category text,
                    unit text NOT NULL,
                    period_date date NOT NULL,
                    year integer,
                    quarter integer,
                    year_month text,
                    source_id text NOT NULL,
                    value double precision NOT NULL,
                    ingested_at timestamptz NOT NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO marts.fct_economic_indicators (
                    indicator_period_key, indicator_code, indicator_name,
                    indicator_category, unit, period_date, year, quarter,
                    year_month, source_id, value, ingested_at
                ) VALUES (
                    :key, :code, 'Phase 1 schema smoke test', 'other',
                    'unit', '2026-11-27', 2026, 4, '2026-11',
                    'phase1_test', 12.5, '2026-11-27T00:00:00Z'
                )
                """
            ),
            {"key": indicator_code, "code": indicator_code},
        )

    try:
        with TestClient(app) as client:
            response = client.get(
                "/indicators/top",
                params={"indicator_code": indicator_code},
            )

        assert response.status_code == 200
        assert response.json()["items"] == [
            {
                "indicator_code": indicator_code,
                "indicator_name": "Phase 1 schema smoke test",
                "period_date": "2026-11-27",
                "value": 12.5,
                "unit": "unit",
                "source_id": "phase1_test",
            }
        ]
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM marts.fct_economic_indicators WHERE indicator_code = :code"),
                {"code": indicator_code},
            )
        engine.dispose()
