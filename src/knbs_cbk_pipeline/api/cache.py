from __future__ import annotations

import hashlib
import json
from typing import Any

import redis
import structlog

from config.settings import settings

REDIS_URL = settings.redis_url
CACHE_TTL_SECONDS = settings.cache_ttl
DATA_VERSION_KEY = "indicators:data_version"

_redis = redis.from_url(REDIS_URL) if REDIS_URL else None
log = structlog.get_logger(__name__)


def compute_etag(items: Any, meta: Any) -> str:
    payload = json.dumps({"meta": meta, "items": items}, sort_keys=True, default=str)
    return f'"{hashlib.sha256(payload.encode()).hexdigest()}"'


def cache_get(key: str) -> str | bytes | None:
    if not _redis:
        return None
    try:
        return _redis.get(key)
    except redis.RedisError:
        log.warning("cache.redis_unavailable", operation="get", exc_info=True)
        return None


def cache_set(key: str, value: str, ttl: int | None = None) -> None:
    if not _redis:
        return
    try:
        _redis.set(key, value, ex=CACHE_TTL_SECONDS if ttl is None else ttl)
    except redis.RedisError:
        log.warning("cache.redis_unavailable", operation="set", exc_info=True)


def get_data_version() -> str | None:
    if not _redis:
        return None
    try:
        version = _redis.get(DATA_VERSION_KEY)
    except redis.RedisError:
        log.warning("cache.redis_unavailable", operation="get_data_version", exc_info=True)
        return None
    if version is None:
        return "0"
    if isinstance(version, bytes):
        return version.decode("ascii")
    return str(version)


def bump_data_version() -> int:
    if not _redis:
        raise RuntimeError("Redis is required to bump the indicator data version")
    try:
        return int(_redis.incr(DATA_VERSION_KEY))
    except redis.RedisError:
        log.exception("cache.data_version_bump_failed")
        raise


def make_cache_key(query: dict[str, Any]) -> str:
    """Create a deterministic cache key from the complete normalized API query."""
    payload = json.dumps(query, sort_keys=True, separators=(",", ":"), default=str)
    return "indicators:cache:" + hashlib.sha256(payload.encode()).hexdigest()


def get_redis():
    return _redis
