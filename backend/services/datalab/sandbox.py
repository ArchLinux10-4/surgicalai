"""
DataLab sandboxed transform executor (DuckDB SQL only).
"""
from __future__ import annotations

import multiprocessing as mp
import os
import re
import tempfile
from typing import Any, Dict, List, Tuple

from .config import TRANSFORM_TIMEOUT_SEC, TRANSFORM_MAX_MEM_MB
from .sql_ident import normalize_columns, quote_ident, table_names_for

TablePayload = Tuple[List[str], List[List[str]]]

_BANNED = re.compile(
    r"\b("
    r"attach|detach|copy|install|load|export|import|pragma|set\s|reset|"
    r"read_csv|read_parquet|read_json|read_csv_auto|read_text|read_blob|"
    r"glob|sniff_csv|parquet_scan|csv_scan|delta_scan|iceberg_scan|"
    r"system|getenv|shell|call|create_secret|httpfs"
    r")\b",
    re.IGNORECASE,
)

_STARTS_OK = re.compile(r"^\s*(--[^\n]*\n\s*)*(with|select)\b", re.IGNORECASE)


class SandboxError(RuntimeError):
    pass


class SqlValidationError(SandboxError):
    pass


def validate_sql(sql: str) -> str:
    if not sql or not sql.strip():
        raise SqlValidationError("empty SQL")
    cleaned = sql.strip().rstrip(";").strip()
    if ";" in cleaned:
        raise SqlValidationError("only a single statement is allowed")
    if not _STARTS_OK.match(cleaned):
        raise SqlValidationError("transform must be a single SELECT/WITH query")
    if _BANNED.search(cleaned):
        raise SqlValidationError("query uses a forbidden operation")
    return cleaned


def _duckdb_lockdown(con, max_mem_mb: int) -> None:
    mem = max(64, int(max_mem_mb * 0.55))
    con.execute("SET enable_external_access=false")
    con.execute("SET allow_community_extensions=false")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    con.execute(f"SET memory_limit='{mem}MB'")
    con.execute("SET threads=2")
    con.execute("SET max_temp_directory_size='32MB'")
    con.execute("SET lock_configuration=true")


def _child(conn_q, tables: Dict[str, TablePayload], sql: str, max_mem_mb: int):
    try:
        os.environ.clear()
        os.environ["PYTHONHASHSEED"] = "0"
        tmp = tempfile.mkdtemp(prefix="datalab_sql_")
        os.chdir(tmp)
    except Exception:
        pass
    try:
        import duckdb
        con = duckdb.connect(database=":memory:")
        _duckdb_lockdown(con, max_mem_mb)

        for ident, (cols, rows) in tables.items():
            safe_cols, _map = normalize_columns(cols)
            col_defs = ", ".join(f"{quote_ident(c)} VARCHAR" for c in safe_cols)
            con.execute(f"CREATE TABLE {quote_ident(ident)} ({col_defs})")
            if rows:
                placeholders = ", ".join(["?"] * len(safe_cols))
                ins = f"INSERT INTO {quote_ident(ident)} VALUES ({placeholders})"
                batch = []
                for r in rows:
                    row = list(r[: len(safe_cols)]) + [""] * max(0, len(safe_cols) - len(r))
                    batch.append([("" if c is None else str(c)) for c in row[: len(safe_cols)]])
                con.executemany(ins, batch)

        cur = con.execute(sql)
        out_cols = [d[0] for d in cur.description] if cur.description else []
        out_rows: List[List[Any]] = []
        for row in cur.fetchall():
            out_rows.append([("" if v is None else v) for v in row])
        con.close()
        conn_q.put(("ok", out_cols, out_rows))
    except MemoryError:
        conn_q.put(("err", "transform exceeded memory limit", []))
    except Exception as e:  # noqa: BLE001
        conn_q.put(("err", f"{type(e).__name__}: {e}", []))


def _spawn_context():
    try:
        return mp.get_context("forkserver")
    except ValueError:
        try:
            return mp.get_context("spawn")
        except ValueError:
            return mp.get_context()


def run_sql(
    tables: Dict[str, TablePayload],
    sql: str,
    timeout_sec: int = TRANSFORM_TIMEOUT_SEC,
    max_mem_mb: int = TRANSFORM_MAX_MEM_MB,
) -> Tuple[List[str], List[List[Any]]]:
    cleaned = validate_sql(sql)
    ctx = _spawn_context()
    q = ctx.Queue()
    p = ctx.Process(target=_child, args=(q, tables, cleaned, max_mem_mb))
    p.start()
    p.join(timeout_sec)
    if p.is_alive():
        p.terminate()
        p.join(2)
        if p.is_alive():
            p.kill()
        raise SandboxError(f"transform timed out after {timeout_sec}s")
    try:
        status, a, b = q.get_nowait()
    except Exception:
        raise SandboxError("transform produced no result (worker crashed)")
    if status == "ok":
        return a, b
    raise SandboxError(a)


# Re-export for callers
__all__ = [
    "SandboxError",
    "SqlValidationError",
    "validate_sql",
    "table_names_for",
    "run_sql",
    "quote_ident",
    "normalize_columns",
]