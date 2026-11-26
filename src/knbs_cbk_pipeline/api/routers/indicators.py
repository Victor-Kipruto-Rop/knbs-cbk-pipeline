from __future__ import annotations

from typing import List
import csv
import io
import datetime as dt

from knbs_cbk_pipeline.api.utils.cursors import encode_cursor, decode_cursor, InvalidCursor
from knbs_cbk_pipeline.api.cache import (
    CACHE_TTL_SECONDS,
    cache_get,
    cache_set,
    compute_etag,
    get_data_version,
    make_cache_key,
)
from knbs_cbk_pipeline.api.auth import get_api_key
from knbs_cbk_pipeline.api.database import get_api_engine
from fastapi import Depends
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import Engine, text, bindparam
import hashlib

from knbs_cbk_pipeline.api.schemas import PaginatedIndicators
import base64
import json


router = APIRouter(prefix="/indicators", tags=["indicators"])


def _problem_response(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        media_type="application/problem+json",
        content={
            "type": "about:blank",
            "title": "Bad Request",
            "status": 400,
            "detail": detail,
        },
    )


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


def _cache_headers(etag: str, cache_status: str) -> dict[str, str]:
    return {
        "ETag": etag,
        "Cache-Control": f"private, max-age={CACHE_TTL_SECONDS}",
        "Vary": "Authorization, X-API-Key",
        "X-Cache": cache_status,
    }


@router.get(
    "/top",
    response_model=PaginatedIndicators,
    summary="Get recent indicators",
    description="Returns recent economic indicators with optional filters, pagination, and CSV export.",
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": {
                        "meta": {
                            "page": 1,
                            "page_size": 3,
                            "total": 9,
                            "next_cursor": "<base64-cursor>",
                            "prev_cursor": None,
                            "has_more": True,
                        },
                        "items": [
                            {
                                "indicator_code": "cbk_repo_rate",
                                "indicator_name": "REPO",
                                "period_date": "2026-09-03",
                                "value": 9.25,
                                "unit": "percent",
                                "source_id": "cbk_key_rates",
                            }
                        ],
                    }
                },
                "text/csv": {"example": "indicator_code,indicator_name,period_date,value,unit,source_id\ncbk_repo_rate,REPO,2026-09-03,9.25,percent,cbk_key_rates\n"},
            }
        }
    },
    dependencies=[Depends(get_api_key)],
)
def top_indicators(
    request: Request,
    response: Response,
    engine: Engine = Depends(get_api_engine),
    indicator_code: List[str] | None = Query(None),
    source_id: List[str] | None = Query(None),
    indicator_name: str | None = Query(None),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    cursor: str | None = Query(None),
    format: str = Query("json"),
) -> PaginatedIndicators | JSONResponse | StreamingResponse:
    """Return recent rows from the fact table.

    - Filtering: `indicator_code` (repeatable), `source_id` (repeatable),
      `indicator_name` (partial, case-insensitive), `start_date` and
      `end_date` (ISO YYYY-MM-DD).
    - Pagination: `page` and `page_size`, or cursor-based `cursor` param.
    - Output: `format=json|csv` (default JSON).
    """
    normalized_format = format.lower()
    if normalized_format not in {"json", "csv"}:
        return _problem_response("format must be either 'json' or 'csv'")

    start_period = None
    if start_date:
        try:
            start_period = dt.date.fromisoformat(start_date)
        except ValueError:
            return _problem_response("start_date must use ISO format YYYY-MM-DD")

    end_period = None
    if end_date:
        try:
            end_period = dt.date.fromisoformat(end_date)
        except ValueError:
            return _problem_response("end_date must use ISO format YYYY-MM-DD")

    if start_period and end_period and start_period > end_period:
        return _problem_response("start_date must be on or before end_date")

    cursor_filters = {
        "indicator_code": sorted(set(indicator_code or [])),
        "source_id": sorted(set(source_id or [])),
        "indicator_name": indicator_name,
        "start_date": start_period.isoformat() if start_period else None,
        "end_date": end_period.isoformat() if end_period else None,
    }
    cursor_query = json.dumps(
        {"filters": cursor_filters, "page_size": page_size},
        sort_keys=True,
        separators=(",", ":"),
    )
    cursor_query_hash = hashlib.sha256(cursor_query.encode()).hexdigest()

    base_sql = (
        "SELECT indicator_code, indicator_name, period_date, value, unit, source_id "
        "FROM marts.fct_economic_indicators"
    )

    conditions: List[str] = []
    bindparams_list = []
    params: dict = {}

    if indicator_code:
        conditions.append("indicator_code IN :indicator_codes")
        bindparams_list.append(bindparam("indicator_codes", expanding=True))
        params["indicator_codes"] = tuple(indicator_code)

    if source_id:
        conditions.append("source_id IN :source_ids")
        bindparams_list.append(bindparam("source_ids", expanding=True))
        params["source_ids"] = tuple(source_id)

    if indicator_name:
        conditions.append("indicator_name ILIKE :indicator_name")
        params["indicator_name"] = f"%{indicator_name}%"

    if start_period:
        conditions.append("period_date >= :start_date")
        params["start_date"] = start_period

    if end_period:
        conditions.append("period_date <= :end_date")
        params["end_date"] = end_period

    # pagination: default page-based
    offset = (page - 1) * page_size
    limit_sql = " LIMIT :limit OFFSET :offset"
    params["limit"] = page_size
    params["offset"] = offset

    order_sql = " ORDER BY period_date DESC, indicator_code DESC, source_id DESC"

    # source_id completes the unique natural key after period_date and indicator_code.
    if cursor is not None:
        try:
            decoded = decode_cursor(cursor)
            cursor_date = dt.date.fromisoformat(decoded["period_date"])
            cursor_code = decoded["indicator_code"]
            cursor_source = decoded["source_id"]
            if decoded.get("query_hash") != cursor_query_hash:
                raise InvalidCursor("cursor does not match filters or page_size")
            if not isinstance(cursor_code, str) or not isinstance(cursor_source, str):
                raise InvalidCursor("cursor ordering fields are invalid")
            conditions.append(
                "(period_date, indicator_code, source_id) "
                "< (:cursor_date, :cursor_code, :cursor_source)"
            )
            params["cursor_date"] = cursor_date
            params["cursor_code"] = cursor_code
            params["cursor_source"] = cursor_source
            params["offset"] = 0
        except (InvalidCursor, KeyError, TypeError, ValueError) as exc:
            return _problem_response(f"Invalid cursor: {exc}")

    cache_query = {
        "api_version": request.app.version,
        "path": request.url.path,
        "filters": cursor_filters,
        "order": ["period_date desc", "indicator_code desc", "source_id desc"],
        "page": page if cursor is None else None,
        "cursor": cursor,
        "page_size": page_size,
        "format": normalized_format,
    }
    data_version = get_data_version()
    cache_key = (
        make_cache_key({**cache_query, "data_version": data_version})
        if data_version is not None
        else None
    )
    cached = cache_get(cache_key) if cache_key is not None else None
    if cached:
        if isinstance(cached, bytes):
            cached = cached.decode()
        cached_body = json.loads(cached)
        etag = compute_etag(cached_body["items"], cached_body["meta"])
        headers = _cache_headers(etag, "HIT")
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        response.headers.update(headers)
        return json.loads(cached)

    where_sql = f" WHERE {' AND '.join(conditions)}" if conditions else ""

    sql = text(base_sql + where_sql + order_sql + limit_sql)
    if bindparams_list:
        sql = sql.bindparams(*bindparams_list)

    # compute total count matching filters for pagination metadata
    count_sql = text("SELECT COUNT(*) AS total FROM marts.fct_economic_indicators" + where_sql)
    if bindparams_list:
        count_sql = count_sql.bindparams(*bindparams_list)

    with engine.connect() as conn:
        total_row = conn.execute(count_sql, params).first()
        total = int(total_row[0]) if total_row is not None else 0
        rows = conn.execute(sql, params).mappings().all()

    results = [dict(r) for r in rows]
    # normalize date objects to ISO strings for JSON/Pydantic validation
    for r in results:
        pd = r.get("period_date")
        if hasattr(pd, "isoformat"):
            r["period_date"] = pd.isoformat()

    meta = {
        "page": page if cursor is None else None,
        "page_size": page_size if cursor is None else None,
        "total": total,
        "next_cursor": None,
        "prev_cursor": None,
        "has_more": False,
    }

    # compute next/prev cursors based on last/first item
    next_cursor = None
    prev_cursor = None
    has_more = False
    if results:
        last = results[-1]
        first = results[0]
        next_cursor = encode_cursor({
            "period_date": last["period_date"],
            "indicator_code": last["indicator_code"],
            "source_id": last["source_id"],
            "query_hash": cursor_query_hash,
        })
        prev_cursor = encode_cursor({
            "period_date": first["period_date"],
            "indicator_code": first["indicator_code"],
            "source_id": first["source_id"],
            "query_hash": cursor_query_hash,
        })
        # a simple heuristic: if total > page*page_size then there are more pages
        has_more = total > page * page_size

    # prepare Link header following RFC 5988
    link_parts: List[str] = []
    if next_cursor:
        if request is not None:
            next_url = str(request.url.include_query_params(cursor=next_cursor, page_size=page_size))
        else:
            next_url = f"/indicators/top?cursor={next_cursor}&page_size={page_size}"
        link_parts.append(f"<{next_url}>; rel=\"next\"")
    if prev_cursor:
        if request is not None:
            prev_url = str(request.url.include_query_params(cursor=prev_cursor, page_size=page_size))
        else:
            prev_url = f"/indicators/top?cursor={prev_cursor}&page_size={page_size}"
        link_parts.append(f"<{prev_url}>; rel=\"prev\"")

    if normalized_format == "csv":
        # Stream CSV directly from DB to avoid building large in-memory strings
        fieldnames = ["indicator_code", "indicator_name", "period_date", "value", "unit", "source_id"]

        def row_iterator():
            # header
            yield ",".join(fieldnames) + "\n"
            # open a new streaming connection
            with engine.connect() as stream_conn:
                stmt = text(base_sql + where_sql + order_sql + limit_sql)
                if bindparams_list:
                    stmt = stmt.bindparams(*bindparams_list)
                result = stream_conn.execution_options(stream_results=True).execute(stmt, params)
                for r in result.mappings():
                    row = dict(r)
                    pd = row.get("period_date")
                    if hasattr(pd, "isoformat"):
                        row["period_date"] = pd.isoformat()
                    vals = [str(row.get(c, "")) for c in fieldnames]
                    yield ",".join(vals) + "\n"

        csv_resp = StreamingResponse(row_iterator(), media_type="text/csv")
        csv_resp.headers["Content-Disposition"] = "attachment; filename=indicators.csv"
        if link_parts:
            csv_resp.headers["Link"] = ", ".join(link_parts)
        return csv_resp

    meta.update({
        "next_cursor": next_cursor,
        "prev_cursor": prev_cursor,
        "has_more": has_more,
    })

    if response is not None and link_parts:
        response.headers["Link"] = ", ".join(link_parts)

    body = {"meta": meta, "items": results}
    body_str = json.dumps(body, default=str)
    etag = compute_etag(results, meta)
    headers = _cache_headers(etag, "MISS")
    response.headers.update(headers)
    if cache_key is not None:
        cache_set(cache_key, body_str)

    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)

    return body
