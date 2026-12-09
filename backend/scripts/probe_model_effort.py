#!/usr/bin/env python3
"""Live check that every offered model accepts every effort level we list.

Opt-in only. Never runs in pytest or CI. Refuses to call a vendor unless both
SURGICALAI_LIVE_PROBE=1 and --yes are set. --dry-run prints the call count and
a worst-case cost and exits without reading keys or calling anyone.

Keys are read from a COPY of the app SQLite database (user_api_keys, decrypted
with the jwt_secret in that same copy). Keys stay in memory and are scrubbed
out of every error string before it is printed or written.

Usage (from backend/):
  SURGICALAI_LIVE_PROBE=1 .venv/bin/python scripts/probe_model_effort.py --dry-run
  SURGICALAI_LIVE_PROBE=1 .venv/bin/python scripts/probe_model_effort.py --mode raw --yes
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND))

_PROMPT = "Reply with the single word OK."
_OUT_CAP = 600
_LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_KEY_RE = re.compile(r"(sk-ant-[A-Za-z0-9_\-]+|sk-[A-Za-z0-9_\-]+|xai-[A-Za-z0-9_\-]+)")
_DB_CANDIDATES = [
    Path.home() / "Library" / "Application Support" / "SurgicalAI" / ".surgicalai" / "surgicalai.db",
    Path.home() / "Library" / "Application Support" / "surgicalai" / ".surgicalai" / "surgicalai.db",
    Path.home() / ".surgicalai" / "surgicalai.db",
]


def scrub(text: str) -> str:
    return _KEY_RE.sub("[redacted]", text or "")[:400]


def load_doc() -> dict:
    path = _BACKEND / "data" / "model_capabilities.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _levels(row: dict) -> list[str] | None:
    levels = (row.get("effort") or {}).get("levels")
    if levels is None:
        return None
    return list(levels)


def build_cases(doc: dict) -> list[dict]:
    """One dict per request: model, provider, variant, level, expect.

    expect is "accept" or "reject". "reject" cases are negative controls and
    never fail the run.
    """
    from routers.settings import CLAUDE_MODELS, GROK_MODELS, OPENAI_MODELS
    from services.openai_model_caps import CAPS

    models = doc["models"]
    cases: list[dict] = []

    for entry in CLAUDE_MODELS:
        mid = entry["id"]
        row = models[mid]
        levels = _levels(row) or []
        thinking = row["thinking"]
        if not levels:
            cases.append({"model": mid, "provider": "anthropic", "variant": "current",
                          "level": None, "thinking": thinking, "expect": "accept"})
            continue
        for level in levels:
            cases.append({"model": mid, "provider": "anthropic", "variant": "effort",
                          "level": level, "thinking": thinking, "expect": "accept"})
        cases.append({"model": mid, "provider": "anthropic", "variant": "omit",
                      "level": None, "thinking": thinking, "expect": "accept"})
    for mid in ("claude-opus-4-6", "claude-sonnet-4-6"):
        cases.append({"model": mid, "provider": "anthropic", "variant": "negative",
                      "level": "xhigh", "thinking": "adaptive", "expect": "reject"})
    cases.append({"model": "claude-sonnet-5", "provider": "anthropic", "variant": "negative",
                  "level": "none", "thinking": "adaptive", "expect": "reject"})

    gpt_ids = [m["id"] for m in OPENAI_MODELS] + ["gpt-4.1", "gpt-5.6-terra", "gpt-6.1-sol"]
    seen = set()
    for mid in gpt_ids:
        if mid in seen:
            continue
        seen.add(mid)
        row = models[mid]
        levels = _levels(row)
        caps = CAPS.get(mid)
        chat = True if caps is None else caps.chat
        if not levels:
            cases.append({"model": mid, "provider": "openai", "variant": "plain",
                          "level": None, "chat": chat, "expect": "accept"})
            continue
        for level in levels:
            cases.append({"model": mid, "provider": "openai", "variant": "plain",
                          "level": level, "chat": chat, "expect": "accept"})
        app_default = (row.get("effort") or {}).get("app_default") or "low"
        top = levels[-1]
        # A tools/stream 400 is a known transport limit (tools_chat), not a wrong level.
        policy = caps.tools_chat if caps is not None else "yes"
        tools_expect = "accept" if chat and policy == "yes" else "inform"
        for level in dict.fromkeys((app_default, top)):
            if level not in levels:
                continue
            cases.append({"model": mid, "provider": "openai", "variant": "tools",
                          "level": level, "chat": chat, "expect": tools_expect})
            if chat:
                cases.append({"model": mid, "provider": "openai", "variant": "stream",
                              "level": level, "chat": chat, "expect": tools_expect})

    for entry in GROK_MODELS:
        mid = entry["id"]
        levels = _levels(models[mid]) or []
        for level in levels:
            cases.append({"model": mid, "provider": "xai", "variant": "plain",
                          "level": level, "expect": "accept"})
        cases.append({"model": mid, "provider": "xai", "variant": "stream",
                      "level": levels[-1], "expect": "accept"})
        cases.append({"model": mid, "provider": "xai", "variant": "omit",
                      "level": None, "expect": "accept"})
        cases.append({"model": mid, "provider": "xai", "variant": "negative",
                      "level": "none", "expect": "reject"})
    cases.append({"model": "grok-4.5", "provider": "xai", "variant": "negative",
                  "level": "xhigh", "expect": "inform"})
    return cases


def worst_case_usd(cases: list[dict]) -> tuple[Decimal, list[str]]:
    from services.pricing import resolve
    total = Decimal("0")
    unpriced = []
    for case in cases:
        price = resolve(case["model"])
        if price is None or price.unpriced:
            unpriced.append(case["model"])
            continue
        out_rate = Decimal(str(price.rates.get("output") or "0"))
        in_rate = Decimal(str(price.rates.get("input") or "0"))
        # Worst case: the whole output cap is billed, plus a short prompt.
        total += (Decimal(_OUT_CAP) / Decimal(1_000_000)) * out_rate
        total += (Decimal(50) / Decimal(1_000_000)) * in_rate
    return total, sorted(set(unpriced))


def find_db(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise SystemExit(f"database not found: {path}")
        return path
    app_support = Path.home() / "Library" / "Application Support"
    found = [p for p in _DB_CANDIDATES if p.is_file()]
    if app_support.is_dir():
        for child in app_support.iterdir():
            candidate = child / ".surgicalai" / "surgicalai.db"
            if candidate.is_file() and candidate not in found:
                found.append(candidate)
    if not found:
        raise SystemExit("no surgicalai.db found; pass --db")
    # Prefer the copy that actually has an API key row.
    best = None
    best_n = -1
    for path in found:
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            n = con.execute("SELECT COUNT(*) FROM user_api_keys").fetchone()[0]
            con.close()
        except sqlite3.Error:
            continue
        if n > best_n:
            best, best_n = path, n
    if best is None:
        raise SystemExit("found a database but could not read user_api_keys")
    return best


def load_keys(db_path: Path, isolate: Path) -> dict[str, str]:
    """Copy the DB into the already-isolated state dir, then decrypt keys.

    database.py binds its path at import, which happens after SURGICALAI_STATE_DIR
    points at ``isolate``. The source database is opened read-only.
    """
    copy = isolate / "surgicalai.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    src.backup(dst)
    src.close()
    dst.close()
    from crypto_utils import decrypt_api_key
    from database import get_user_api_key
    read = sqlite3.connect(copy)
    rows = read.execute(
        "SELECT user_id, key_type FROM user_api_keys WHERE key_type IN ('anthropic','openai','grok')"
    ).fetchall()
    read.close()
    keys: dict[str, str] = {}
    for user_id, key_type in rows:
        if key_type in keys:
            continue
        cipher = get_user_api_key(user_id, key_type)
        plain = decrypt_api_key(cipher) if cipher else ""
        if plain:
            keys[key_type] = plain
    return keys


def _status(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    return code if isinstance(code, int) else None


def _usage_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    from services.pricing import UsageTokens, compute_cost, nano_to_usd_str
    cost = compute_cost(model, UsageTokens(input_tokens=input_tokens, output_tokens=output_tokens))
    if cost.cost_nano_usd is None:
        return Decimal("0")
    return Decimal(nano_to_usd_str(cost.cost_nano_usd))


def _anthropic_call(client, case: dict) -> tuple[int, int]:
    kwargs = {
        "model": case["model"],
        "max_tokens": _OUT_CAP,
        "messages": [{"role": "user", "content": _PROMPT}],
    }
    if case["thinking"] == "adaptive":
        kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
    elif case["thinking"] == "budget":
        # budget_tokens must be >= 1024 and strictly less than max_tokens.
        kwargs["max_tokens"] = max(_OUT_CAP, 2048)
        kwargs["thinking"] = {"type": "enabled", "budget_tokens": 1024}
    if case["level"]:
        kwargs["output_config"] = {"effort": case["level"]}
    msg = client.messages.create(**kwargs)
    usage = getattr(msg, "usage", None)
    return (getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)


def _openai_tools():
    return [{"type": "function", "function": {
        "name": "ping", "description": "ping",
        "parameters": {"type": "object", "properties": {}},
    }}]


def _openai_call(client, case: dict) -> tuple[int, int]:
    level = case["level"]
    if not case.get("chat", True):
        kwargs = {"model": case["model"], "input": _PROMPT, "max_output_tokens": _OUT_CAP, "store": False}
        if level:
            kwargs["reasoning"] = {"effort": level}
        if case["variant"] == "tools":
            kwargs["tools"] = [{"type": "function", "name": "ping", "description": "ping",
                                "parameters": {"type": "object", "properties": {}}}]
        resp = client.responses.create(**kwargs)
        usage = getattr(resp, "usage", None)
        return (getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)

    token_key = "max_tokens" if case["level"] is None and case["model"].startswith("gpt-4") else "max_completion_tokens"
    kwargs = {"model": case["model"], "messages": [{"role": "user", "content": _PROMPT}], token_key: _OUT_CAP}
    if level:
        kwargs["reasoning_effort"] = level
    if case["variant"] == "tools":
        kwargs["tools"] = _openai_tools()
    if case["variant"] == "stream":
        kwargs["stream"] = True
        kwargs["tools"] = _openai_tools()
        stream = client.chat.completions.create(**kwargs)
        in_tok = out_tok = 0
        for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage:
                in_tok = getattr(usage, "prompt_tokens", 0) or in_tok
                out_tok = getattr(usage, "completion_tokens", 0) or out_tok
        return in_tok, out_tok
    resp = client.chat.completions.create(**kwargs)
    usage = getattr(resp, "usage", None)
    return (getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0)


def _grok_call(client, case: dict) -> tuple[int, int]:
    kwargs = {
        "model": case["model"],
        "messages": [{"role": "user", "content": _PROMPT}],
        "max_tokens": _OUT_CAP,
    }
    if case["level"]:
        kwargs["reasoning_effort"] = case["level"]
    if case["variant"] == "stream":
        kwargs["stream"] = True
        stream = client.chat.completions.create(**kwargs)
        in_tok = out_tok = 0
        for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage:
                in_tok = getattr(usage, "prompt_tokens", 0) or in_tok
                out_tok = getattr(usage, "completion_tokens", 0) or out_tok
        return in_tok, out_tok
    resp = client.chat.completions.create(**kwargs)
    usage = getattr(resp, "usage", None)
    return (getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0)


def run(cases: list[dict], keys: dict[str, str], max_usd: Decimal, out_path: Path) -> int:
    import anthropic
    from openai import OpenAI
    from services.grok_provider import GROK_BASE_URL

    clients = {}
    if keys.get("anthropic"):
        clients["anthropic"] = anthropic.Anthropic(api_key=keys["anthropic"], timeout=90.0)
    if keys.get("openai"):
        clients["openai"] = OpenAI(api_key=keys["openai"], timeout=90.0)
    if keys.get("grok"):
        clients["xai"] = OpenAI(api_key=keys["grok"], base_url=GROK_BASE_URL, timeout=90.0)

    results = []
    spent = Decimal("0")
    aborted = set()
    callers = {"anthropic": _anthropic_call, "openai": _openai_call, "xai": _grok_call}
    for case in cases:
        provider = case["provider"]
        record = {**{k: case[k] for k in ("model", "provider", "variant", "level", "expect")},
                  "http_status": None, "ok": False, "error": ""}
        if provider in aborted or provider not in clients:
            record["error"] = "skipped: provider aborted or no key"
            results.append(record)
            continue
        if spent >= max_usd:
            record["error"] = "skipped: cost cap"
            results.append(record)
            continue
        try:
            in_tok, out_tok = callers[provider](clients[provider], case)
            record["http_status"] = 200
            record["ok"] = case["expect"] != "reject"
            spent += _usage_usd(case["model"], in_tok, out_tok)
        except Exception as exc:  # vendor SDK errors; message is scrubbed below
            status = _status(exc)
            record["http_status"] = status
            record["error"] = scrub(str(exc))
            accepted = status is not None and status < 400
            record["ok"] = (case["expect"] == "reject" and status is not None and 400 <= status < 500)
            if case["expect"] == "inform":
                record["ok"] = True
            if status == 429:
                import time
                time.sleep(2)
                try:
                    in_tok, out_tok = callers[provider](clients[provider], case)
                    record.update(http_status=200, ok=case["expect"] != "reject", error="")
                    spent += _usage_usd(case["model"], in_tok, out_tok)
                except Exception as exc2:
                    record["http_status"] = _status(exc2)
                    record["error"] = scrub(str(exc2))
            text = record["error"].lower()
            if status == 429 or "quota" in text or "billing" in text or "credit" in text or "insufficient" in text:
                aborted.add(provider)
        results.append(record)
        print(f"{record['provider']:10} {record['model']:22} {record['variant']:9} "
              f"{str(record['level']):7} {record['http_status']} {'ok' if record['ok'] else 'FAIL'}",
              flush=True)

    out_path.write_text(json.dumps({"spent_usd_estimate": str(spent), "results": results}, indent=2) + "\n")
    failed = [r for r in results if r["expect"] == "accept" and not r["ok"]]
    print(f"\nreport: {out_path}")
    print(f"spent (estimate from usage): ${spent}")
    print(f"failures: {len(failed)} / {len(results)}")
    for row in failed:
        print(f"  {row['model']} {row['variant']} {row['level']}: {row['http_status']} {row['error'][:180]}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("raw", "app"), default="raw")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--db", default="")
    parser.add_argument("--max-usd", default="3.00")
    parser.add_argument("--out", default="")
    parser.add_argument("--only", default="", help="comma-separated model ids to probe")
    args = parser.parse_args()

    # Point the app's SQLite at a throwaway dir before the first import of
    # database (routers.settings imports it). The live DB is only ever opened
    # read-only, below, and only when a real run is authorized.
    isolate = Path(tempfile.mkdtemp(prefix="surgicalai-probe-"))
    os.environ["SURGICALAI_STATE_DIR"] = str(isolate)
    os.environ["DATABASE_URL"] = ""
    try:
        return _main(args, isolate)
    finally:
        shutil.rmtree(isolate, ignore_errors=True)


def _main(args, isolate: Path) -> int:
    cases = build_cases(load_doc())
    if args.only:
        wanted = {part.strip() for part in args.only.split(",") if part.strip()}
        cases = [case for case in cases if case["model"] in wanted]
        if not cases:
            print("no cases for", ", ".join(sorted(wanted)))
            return 2
    estimate, unpriced = worst_case_usd(cases)
    by_provider: dict[str, int] = {}
    for case in cases:
        by_provider[case["provider"]] = by_provider.get(case["provider"], 0) + 1
    print(f"calls: {len(cases)}  {by_provider}")
    print(f"worst-case cost (600 output tokens each): ${estimate.quantize(Decimal('0.01'))}")
    if unpriced:
        print("unpriced (counted as $0):", ", ".join(unpriced))
    if args.dry_run:
        return 0
    if os.environ.get("SURGICALAI_LIVE_PROBE") != "1" or not args.yes:
        print("refusing: set SURGICALAI_LIVE_PROBE=1 and pass --yes")
        return 2
    if estimate > Decimal(args.max_usd):
        print(f"refusing: worst case ${estimate} exceeds --max-usd {args.max_usd}")
        return 2
    keys = load_keys(find_db(args.db or None), isolate)
    print("keys present:", ", ".join(sorted(keys)) or "(none)")
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "surgicalai-effort-probe.json"
    if args.mode == "app":
        return run_app(cases, keys, Decimal(args.max_usd), out)
    return run(cases, keys, Decimal(args.max_usd), out)


def _app_cases(cases: list[dict]) -> list[dict]:
    """One default call, the top listed level, and max (clamped) per model.

    The raw probe already asked the vendor about every listed level. This pass
    checks that the app's own request builders send a shape the vendor accepts.
    """
    picked = []
    seen = set()
    for case in cases:
        if case["model"] in ("claude-sonnet-4-5", "claude-opus-4-1"):
            continue  # this account gets 404; both were retired before this change
        if case["variant"] in ("negative",) or case["expect"] == "reject":
            continue
        key = (case["provider"], case["model"], case.get("variant"), case.get("level"))
        if case["variant"] in ("tools", "stream") and case["level"] not in (None, "low", "high", "xhigh", "max"):
            continue
        if key in seen:
            continue
        seen.add(key)
        # Keep the plain/effort/omit/current cases, plus tools at the extremes only.
        if case["variant"] in ("tools", "stream") and case["level"] not in ("low", "high", "xhigh", "max"):
            continue
        picked.append(case)
    return picked


def run_app(cases: list[dict], keys: dict[str, str], max_usd: Decimal, out_path: Path) -> int:
    """Send the same matrix through the app's request builders."""
    import anthropic
    from openai import OpenAI
    import services.model_capabilities as caps
    import services.pipeline.llm_calls as llm
    from services.grok_provider import GROK_BASE_URL
    from services.grok_retry import grok_chat_create_with_billing_guard
    from services.pipeline.model_caps import _get_effort_kwargs, _get_thinking_kwargs

    clients = {}
    if keys.get("anthropic"):
        clients["anthropic"] = anthropic.Anthropic(api_key=keys["anthropic"], timeout=90.0)
    if keys.get("openai"):
        clients["openai"] = OpenAI(api_key=keys["openai"], timeout=90.0)
    if keys.get("grok"):
        clients["xai"] = OpenAI(api_key=keys["grok"], base_url=GROK_BASE_URL, timeout=90.0)

    chosen = {"level": ""}
    real_get = llm.get_setting

    def fake_get(key, default=""):
        if key == "reasoning_effort":
            return chosen["level"]
        return real_get(key, default)

    llm.get_setting = fake_get
    results = []
    spent = Decimal("0")
    try:
        for case in _app_cases(cases):
            provider = case["provider"]
            chosen["level"] = case["level"] or ""
            caps.user_effort_setting = lambda level=chosen["level"]: level if level in caps.VALID_EFFORTS else ""
            record = {**{k: case[k] for k in ("model", "provider", "variant", "level", "expect")},
                      "http_status": None, "ok": False, "error": ""}
            if provider not in clients:
                record["error"] = "skipped: no key"
                results.append(record)
                continue
            if spent >= max_usd:
                record["error"] = "skipped: cost cap"
                results.append(record)
                continue
            try:
                if provider == "anthropic":
                    kwargs = {
                        "model": case["model"],
                        "max_tokens": 2048,
                        "messages": [{"role": "user", "content": _PROMPT}],
                    }
                    kwargs.update(_get_thinking_kwargs(case["model"], 1024))
                    kwargs.update(_get_effort_kwargs(case["model"]))
                    if kwargs.get("thinking", {}).get("budget_tokens"):
                        kwargs["max_tokens"] = max(kwargs["max_tokens"], kwargs["thinking"]["budget_tokens"] + 256)
                    msg = clients["anthropic"].messages.create(**kwargs)
                    usage = getattr(msg, "usage", None)
                    spent += _usage_usd(case["model"], getattr(usage, "input_tokens", 0) or 0,
                                        getattr(usage, "output_tokens", 0) or 0)
                elif provider == "openai":
                    client = clients["openai"]
                    extra = {}
                    if case["variant"] in ("tools", "stream"):
                        extra["tools"] = _openai_tools()
                    if case["variant"] == "stream":
                        extra["stream"] = True
                    resp = llm._chat_create(client, case["model"],
                                             [{"role": "user", "content": _PROMPT}], **extra)
                    if extra.get("stream"):
                        for chunk in resp:
                            usage = getattr(chunk, "usage", None)
                            if usage:
                                spent += _usage_usd(case["model"], getattr(usage, "prompt_tokens", 0) or 0,
                                                    getattr(usage, "completion_tokens", 0) or 0)
                    else:
                        usage = getattr(resp, "usage", None)
                        spent += _usage_usd(
                            case["model"],
                            getattr(usage, "input_tokens", None) or getattr(usage, "prompt_tokens", 0) or 0,
                            getattr(usage, "output_tokens", None) or getattr(usage, "completion_tokens", 0) or 0,
                        )
                else:
                    kwargs = {"messages": [{"role": "user", "content": _PROMPT}], "max_tokens": _OUT_CAP}
                    if case["variant"] == "stream":
                        resp = llm._chat_create(clients["xai"], case["model"],
                                                 kwargs["messages"], stream=True, max_tokens=_OUT_CAP)
                        for _chunk in resp:
                            pass
                    else:
                        grok_chat_create_with_billing_guard(
                            clients["xai"], case["model"], kwargs["messages"], max_tokens=_OUT_CAP)
                record["http_status"] = 200
                record["ok"] = True
            except Exception as exc:
                record["http_status"] = _status(exc)
                record["error"] = scrub(str(exc))
                record["ok"] = case["expect"] != "accept"
            results.append(record)
            print(f"{record['provider']:10} {record['model']:22} {record['variant']:9} "
                  f"{str(record['level']):7} {record['http_status']} {'ok' if record['ok'] else 'FAIL'}",
                  flush=True)
    finally:
        llm.get_setting = real_get

    out_path.write_text(json.dumps({"mode": "app", "spent_usd_estimate": str(spent), "results": results}, indent=2) + "\n")
    failed = [r for r in results if r["expect"] == "accept" and not r["ok"]]
    print(f"\nreport: {out_path}")
    print(f"spent (estimate from usage): ${spent}")
    print(f"failures: {len(failed)} / {len(results)}")
    for row in failed:
        print(f"  {row['model']} {row['variant']} {row['level']}: {row['http_status']} {row['error'][:180]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
