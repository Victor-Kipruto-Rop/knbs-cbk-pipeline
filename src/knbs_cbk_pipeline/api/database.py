from __future__ import annotations

from fastapi import Request
from sqlalchemy import Engine


def get_api_engine(request: Request) -> Engine:
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise RuntimeError("API database engine is not initialized")
    return engine
