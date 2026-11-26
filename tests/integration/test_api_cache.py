from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text

from knbs_cbk_pipeline.api import cache
from knbs_cbk_pipeline.api.app import app
from knbs_cbk_pipeline.warehouse.loaders.postgres_loader import get_engine


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, ex: int) -> None:
        self.values[key] = value
        self.ttls[key] = ex

    def sadd(self, key: str, value: str) -> None:
        del key, value

    def incr(self, key: str) -> int:
        value = int(self.values.get(key, "0")) + 1
        self.values[key] = str(value)
        return value


class UnavailableRedis:
    def get(self, key: str) -> None:
        del key
        raise RedisConnectionError("Redis unavailable")


def test_cache_does_not_mix_page_one_and_page_two(monkeypatch) -> None:
    engine = get_engine()
    indicator_code = f"cache_page_{uuid4().hex}"
    redis_store = MemoryRedis()
    monkeypatch.setattr(cache, "_redis", redis_store)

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
                ) VALUES
                    (:key_1, :code, 'Cache test', 'other', 'unit',
                     '2026-02-02', 2026, 1, '2026-02', 'cache_test', 2,
                     '2026-02-03T00:00:00Z'),
                    (:key_2, :code, 'Cache test', 'other', 'unit',
                     '2026-02-01', 2026, 1, '2026-02', 'cache_test', 1,
                     '2026-02-03T00:00:00Z')
                """
            ),
            {
                "key_1": f"{indicator_code}_1",
                "key_2": f"{indicator_code}_2",
                "code": indicator_code,
            },
        )

    try:
        with TestClient(app) as client:
            params = {"indicator_code": indicator_code, "page_size": 1}
            api_engine = app.state.db_engine

            page_one = client.get("/indicators/top", params={**params, "page": 1})
            page_two = client.get("/indicators/top", params={**params, "page": 2})

            assert page_one.status_code == 200
            assert page_two.status_code == 200
            assert page_one.json()["items"][0]["period_date"] == "2026-02-02"
            assert page_two.json()["items"][0]["period_date"] == "2026-02-01"
            etag = page_one.headers["etag"]
            assert etag.startswith('"') and etag.endswith('"')
            assert page_one.headers["cache-control"].startswith("private, max-age=")
            assert page_one.headers["vary"] == "Authorization, X-API-Key"
            assert set(redis_store.ttls.values()) == {cache.CACHE_TTL_SECONDS}

            hit_304 = client.get(
                "/indicators/top",
                params={**params, "page": 1},
                headers={"If-None-Match": f'"different", W/{etag}'},
            )
            assert hit_304.status_code == 304
            assert hit_304.headers["etag"] == etag
            assert hit_304.headers["cache-control"].startswith("private, max-age=")
            assert hit_304.headers["vary"] == "Authorization, X-API-Key"

            with engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        UPDATE marts.fct_economic_indicators
                        SET value = 99
                        WHERE indicator_code = :code AND period_date = '2026-02-02'
                        """
                    ),
                    {"code": indicator_code},
                )
            assert cache.bump_data_version() == 1
            versioned_page_one = client.get("/indicators/top", params={**params, "page": 1})
            assert versioned_page_one.json()["items"][0]["value"] == 99

            redis_store.values = {
                key: value
                for key, value in redis_store.values.items()
                if not key.startswith("indicators:cache:")
            }
            miss_304 = client.get(
                "/indicators/top",
                params={**params, "page": 1},
                headers={"If-None-Match": "*"},
            )
            assert miss_304.status_code == 304

            monkeypatch.setattr(cache, "_redis", UnavailableRedis())
            redis_down_response = client.get("/indicators/top", params={**params, "page": 1})
            assert redis_down_response.status_code == 200
            assert redis_down_response.json()["items"][0]["value"] == 99
            monkeypatch.setattr(cache, "_redis", redis_store)

            def unexpected_database_access(*args, **kwargs):
                pytest.fail("cache hit should not touch the database")

            with monkeypatch.context() as context:
                context.setattr(api_engine, "connect", unexpected_database_access)
                cached_page_one = client.get(
                    "/indicators/top",
                    params={**params, "page": 1},
                )
            assert cached_page_one.status_code == 200
            assert cached_page_one.json() == versioned_page_one.json()
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM marts.fct_economic_indicators WHERE indicator_code = :code"),
                {"code": indicator_code},
            )
        engine.dispose()
