from __future__ import annotations

from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text

from config.settings import settings
from knbs_cbk_pipeline.api import cache
from knbs_cbk_pipeline.api.app import app
from knbs_cbk_pipeline.warehouse.loaders import postgres_loader
from knbs_cbk_pipeline.warehouse.loaders.postgres_loader import get_engine


class UnavailableRedis:
    def get(self, key: str) -> None:
        del key
        raise RedisConnectionError("Redis unavailable")


def test_api_reuses_one_bounded_engine_for_50_requests(monkeypatch) -> None:
    setup_engine = get_engine()
    assert get_engine() is setup_engine
    with setup_engine.begin() as connection:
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
    setup_engine.dispose()

    original_create_engine = postgres_loader.create_engine
    created_engines = []

    def track_engine_creation(*args, **kwargs):
        engine = original_create_engine(*args, **kwargs)
        created_engines.append(engine)
        return engine

    monkeypatch.setattr(postgres_loader, "create_engine", track_engine_creation)
    monkeypatch.setattr(cache, "_redis", UnavailableRedis())

    try:
        with TestClient(app) as client:
            assert len(created_engines) == 1
            api_engine = created_engines[0]
            api_pool = api_engine.pool
            for page in range(1, 51):
                response = client.get(
                    "/indicators/top",
                    params={
                        "indicator_code": "engine_lifecycle_test_no_rows",
                        "page": page,
                    },
                )
                assert response.status_code == 200

            assert api_engine.pool.size() == settings.db_pool_size
            assert api_engine.pool._max_overflow == settings.db_max_overflow
            assert api_engine.pool.checkedout() == 0
            with api_engine.connect() as connection:
                statement_timeout = connection.execute(
                    text(
                        """
                        SELECT current_setting('statement_timeout')::interval
                            = (:timeout_ms * interval '1 millisecond')
                        """
                    ),
                    {"timeout_ms": settings.db_statement_timeout_ms},
                ).scalar_one()
                application_name = connection.execute(
                    text("SELECT current_setting('application_name')")
                ).scalar_one()
        assert statement_timeout
        assert application_name == "knbs-cbk-api"
        assert len(created_engines) == 1
        assert api_engine.pool is not api_pool
    finally:
        for engine in created_engines:
            engine.dispose()
