from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from knbs_cbk_pipeline.api.app import app
from knbs_cbk_pipeline.api.utils.cursors import encode_cursor
from knbs_cbk_pipeline.warehouse.loaders.postgres_loader import get_engine


@pytest.mark.parametrize("page_size", [1, 7, 100])
def test_cursor_pagination_walks_all_matching_postgres_rows(page_size: int) -> None:
    engine = get_engine()
    prefix = f"pagination_{uuid4().hex}"
    indicator_codes = [f"{prefix}_indicator_{index}" for index in range(5)]
    source_ids = [f"{prefix}_source_{index}" for index in range(2)]
    rows = []

    for day_offset in range(25):
        period_date = date(2026, 1, 1) + timedelta(days=day_offset)
        for indicator_code in indicator_codes:
            for source_id in source_ids:
                rows.append(
                    {
                        "key": f"{period_date}_{indicator_code}_{source_id}",
                        "indicator_code": indicator_code,
                        "period_date": period_date,
                        "source_id": source_id,
                        "ingested_at": datetime(2026, 2, 1, tzinfo=UTC),
                    }
                )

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
                    :key, :indicator_code, :indicator_code, 'other',
                    'unit', :period_date, 2026, 1, '2026-01',
                    :source_id, 1, :ingested_at
                )
                """
            ),
            [
                {
                    **row,
                    "indicator_code": row["indicator_code"],
                    "period_date": row["period_date"].isoformat(),
                    "ingested_at": row["ingested_at"].isoformat(),
                }
                for row in rows
            ],
        )

    try:
        with TestClient(app) as client:
            cursor = None
            actual = []
            page_count = 0

            while True:
                params = {
                    "indicator_code": indicator_codes,
                    "page_size": page_size,
                }
                if cursor is not None:
                    params["cursor"] = cursor

                response = client.get("/indicators/top", params=params)
                assert response.status_code == 200
                body = response.json()
                actual.extend(
                    (item["period_date"], item["indicator_code"], item["source_id"])
                    for item in body["items"]
                )
                page_count += 1

                if not body["meta"]["has_more"]:
                    break

                cursor = body["meta"]["next_cursor"]
                assert cursor
                assert page_count <= len(rows)

                if page_count == 1:
                    mismatched_filter = client.get(
                        "/indicators/top",
                        params={
                            "indicator_code": f"{prefix}_different",
                            "page_size": page_size,
                            "cursor": cursor,
                        },
                    )
                    assert mismatched_filter.status_code == 400
                    assert mismatched_filter.headers["content-type"].startswith(
                        "application/problem+json"
                    )

                    mismatched_page_size = client.get(
                        "/indicators/top",
                        params={
                            "indicator_code": indicator_codes,
                            "page_size": page_size + 1 if page_size < 100 else 99,
                            "cursor": cursor,
                        },
                    )
                    assert mismatched_page_size.status_code == 400
                    assert mismatched_page_size.headers["content-type"].startswith(
                        "application/problem+json"
                    )

            expected = sorted(
                (
                    (row["period_date"].isoformat(), row["indicator_code"], row["source_id"])
                    for row in rows
                ),
                reverse=True,
            )
            assert actual == expected
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM marts.fct_economic_indicators WHERE indicator_code LIKE :prefix"),
                {"prefix": f"{prefix}%"},
            )
        engine.dispose()


@pytest.mark.parametrize(
    ("params", "detail_fragment"),
    [
        ({"start_date": "not-a-date"}, "start_date"),
        ({"end_date": "2026-02-30"}, "end_date"),
        ({"start_date": "2026-12-01", "end_date": "2026-01-01"}, "on or before"),
        ({"format": "xml"}, "format"),
        ({"cursor": "not-a-cursor"}, "Invalid cursor"),
        ({"cursor": ""}, "Invalid cursor"),
    ],
)
def test_invalid_query_returns_problem_detail(
    params: dict[str, str], detail_fragment: str
) -> None:
    with TestClient(app) as client:
        response = client.get("/indicators/top", params=params)

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Bad Request"
    assert problem["status"] == 400
    assert detail_fragment in problem["detail"]


def test_expired_cursor_returns_problem_detail() -> None:
    cursor = encode_cursor(
        {
            "period_date": "2026-11-27",
            "indicator_code": "expired",
            "source_id": "expired",
            "query_hash": "expired",
        },
        ttl=-1,
    )

    with TestClient(app) as client:
        response = client.get("/indicators/top", params={"cursor": cursor})

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")
    assert "Invalid cursor" in response.json()["detail"]
