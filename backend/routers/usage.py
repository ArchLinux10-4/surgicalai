"""Admin usage ledger diagnostics and export."""
import csv
import io
import json
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from database import get_db_ctx, get_setting
from routers.debug import _require_admin
from services.pricing import nano_to_usd_str
from services.usage_meter import diagnostics, flush, reprice_unpriced_rows

router = APIRouter()


@router.get("/diagnostics")
def usage_diagnostics(request: Request):
    _require_admin(request)
    diag = diagnostics()
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM llm_usage_events WHERE unattributed = 1"
        ).fetchone()
        unattr = int(row["c"] if row else 0)
        row2 = conn.execute(
            "SELECT COUNT(*) AS c FROM llm_usage_events WHERE unpriced = 1"
        ).fetchone()
        unpriced = int(row2["c"] if row2 else 0)
        row3 = conn.execute(
            "SELECT COUNT(*) AS c FROM llm_usage_events WHERE estimated = 1"
        ).fetchone()
        estimated = int(row3["c"] if row3 else 0)
    diag["unattributed_rows"] = unattr
    diag["unpriced_rows"] = unpriced
    diag["estimated_rows"] = estimated
    return diag


@router.post("/reprice")
def usage_reprice(request: Request):
    _require_admin(request)
    n = reprice_unpriced_rows()
    return {"ok": True, "updated": n}


@router.get("/export")
def usage_export(
    request: Request,
    from_ts: str = "",
    to_ts: str = "",
    session_id: str = "",
):
    _require_admin(request)
    flush(2.0)
    clauses = ["1=1"]
    params: list = []
    if from_ts:
        clauses.append("created_at >= ?")
        params.append(from_ts)
    if to_ts:
        clauses.append("created_at <= ?")
        params.append(to_ts)
    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)
    sql = (
        "SELECT id, created_at, session_id, turn_id, user_id, provider, model, "
        "requested_model, purpose, input_tokens, cache_read_tokens, cache_write_tokens, "
        "output_tokens, reasoning_tokens, web_search_calls, cost_nano_usd, status, "
        "estimated, unpriced, unattributed, provider_request_id, price_version "
        f"FROM llm_usage_events WHERE {' AND '.join(clauses)} ORDER BY created_at ASC"
    )
    with get_db_ctx() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "id", "created_at", "session_id", "turn_id", "user_id", "provider", "model",
        "requested_model", "purpose", "input_tokens", "cache_read_tokens",
        "cache_write_tokens", "output_tokens", "reasoning_tokens", "web_search_calls",
        "cost_usd", "status", "estimated", "unpriced", "unattributed",
        "provider_request_id", "price_version",
    ])
    for r in rows:
        d = dict(r)
        nano = d.get("cost_nano_usd")
        w.writerow([
            d.get("id"), d.get("created_at"), d.get("session_id"), d.get("turn_id"),
            d.get("user_id"), d.get("provider"), d.get("model"), d.get("requested_model"),
            d.get("purpose"), d.get("input_tokens"), d.get("cache_read_tokens"),
            d.get("cache_write_tokens"), d.get("output_tokens"), d.get("reasoning_tokens"),
            d.get("web_search_calls"), nano_to_usd_str(nano) if nano is not None else "",
            d.get("status"), d.get("estimated"), d.get("unpriced"), d.get("unattributed"),
            d.get("provider_request_id"), d.get("price_version"),
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=usage_export.csv"},
    )