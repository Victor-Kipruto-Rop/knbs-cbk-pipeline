from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from config.settings import settings
from knbs_cbk_pipeline.api.routers.indicators import router as indicators_router
from knbs_cbk_pipeline.warehouse.loaders.postgres_loader import create_configured_engine


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = create_configured_engine(settings.database_url, "knbs-cbk-api")
    app.state.db_engine = engine
    try:
        yield
    finally:
        engine.dispose()
        del app.state.db_engine


def create_app() -> FastAPI:
    app = FastAPI(
        title="KNBS CBK Pipeline API",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.include_router(indicators_router)

    @app.get("/health", tags=["operations"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app

app = create_app()
