#!/usr/bin/env python3
"""Plan-build streaming check against a REAL backend process and a FAKE model server.

Starts (1) a local fake of the Anthropic and OpenAI HTTP APIs that streams text
slowly, and (2) the real FastAPI backend (uvicorn) pointed at it through
ANTHROPIC_BASE_URL / OPENAI_BASE_URL. It then seeds a one-step plan, runs
POST /api/chat/plans/implement, and records every SSE event with its arrival
time so you can see whether `edit_live` cards arrive WHILE the model is still
writing, or only after it finished.

Usage (from repo root):
  backend/.venv/bin/python scripts/e2e_plan_stream.py [--backend-dir backend]
      [--scenario both|openai_only] [--model gpt-6.2-sol]

Exit code 0 when live typing events arrived before the step finished.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

EDIT_JSON = {
    "filename": "a.py",
    "symbol": "run",
    "description": "return 2",
    "new_code": "def run():\n    value = 1\n    value += 1\n    total = value * 2\n    return total\n",
}
EDIT_TEXT = "<surgical_edit>" + json.dumps(EDIT_JSON) + "</surgical_edit>"
FILE_V1 = "def run():\n    return 1\n"
CHUNK = 6
DELAY_S = 0.05


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ── fake model server ───────────────────────────────────────────────────────

requests_log: list[dict] = []


def _flatten(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_flatten(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(_flatten(v) for v in value.values())
    return ""


PLANS_REQUEST = '<plans_request>{"action":"search","query":"billing"}</plans_request>'


def reply_for(body: dict) -> str:
    blob = _flatten(body.get("system")) + _flatten(body.get("instructions")) + _flatten(body.get("messages")) + _flatten(body.get("input"))
    # plans-lookup scenario (scripts/e2e_plan_link_cards.py): first ask for the
    # tool, then answer in words with no link once the tool result is in view.
    if "find my billing plan" in blob.lower():
        return "Found it: Billing retries." if "](#plan/" in blob else PLANS_REQUEST
    if "exactly ONE <surgical_edit>" in blob or "ONE <surgical_edit> block" in blob:
        return EDIT_TEXT
    return "OK"


PLANS_ARGS = json.dumps({"action": "search", "query": "billing"})


def wants_plans_call(body: dict) -> bool:
    """GPT and Grok get native function tools in Ask and Plan: call request_plans once."""
    blob = _flatten(body.get("messages")) + _flatten(body.get("input"))
    if "find my billing plan" not in blob.lower() or "](#plan/" in blob:
        return False
    for tool in body.get("tools") or []:
        name = tool.get("name") or (tool.get("function") or {}).get("name")
        if name == "request_plans":
            return True
    return False


def make_fake() -> FastAPI:
    app = FastAPI()

    def log(kind: str, body: dict):
        requests_log.append({
            "t": time.time(),
            "kind": kind,
            "model": body.get("model"),
            "stream": bool(body.get("stream")),
            "has_tools": bool(body.get("tools")),
            "edit": reply_for(body) == EDIT_TEXT,
        })

    def pieces(text: str):
        for i in range(0, len(text), CHUNK):
            yield text[i:i + CHUNK]

    @app.get("/v1/models")
    async def models():
        return {"object": "list", "data": [{"id": "gpt-4.1", "object": "model", "created": 0, "owned_by": "x"}]}

    @app.post("/v1/messages")
    async def anthropic_messages(request: Request):
        body = await request.json()
        log("anthropic.messages", body)
        text = reply_for(body)
        model = body.get("model") or "claude"
        if not body.get("stream"):
            return JSONResponse({
                "id": "msg_1", "type": "message", "role": "assistant", "model": model,
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": max(1, len(text) // 4)},
            })

        async def gen():
            import asyncio
            def ev(name, data):
                return f"event: {name}\ndata: {json.dumps(data)}\n\n"
            yield ev("message_start", {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": model,
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1}}})
            yield ev("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            for piece in pieces(text):
                yield ev("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}})
                await asyncio.sleep(DELAY_S)
            yield ev("content_block_stop", {"type": "content_block_stop", "index": 0})
            yield ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                       "usage": {"output_tokens": max(1, len(text) // 4)}})
            yield ev("message_stop", {"type": "message_stop"})

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        log("openai.chat", body)
        text = reply_for(body)
        model = body.get("model") or "gpt"
        if wants_plans_call(body):
            async def call_gen():
                def chunk(delta, finish=None):
                    return "data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": model,
                                                  "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
                yield chunk({"role": "assistant", "content": ""})
                yield chunk({"tool_calls": [{"index": 0, "id": "call_plans", "type": "function",
                                             "function": {"name": "request_plans", "arguments": PLANS_ARGS}}]})
                yield chunk({}, "tool_calls")
                yield "data: [DONE]\n\n"
            return StreamingResponse(call_gen(), media_type="text/event-stream")
        if not body.get("stream"):
            return JSONResponse({
                "id": "c1", "object": "chat.completion", "created": 0, "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": max(1, len(text) // 4), "total_tokens": 20},
            })

        async def gen():
            import asyncio
            def chunk(delta, finish=None):
                return "data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": model,
                                              "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"
            yield chunk({"role": "assistant", "content": ""})
            for piece in pieces(text):
                yield chunk({"content": piece})
                await asyncio.sleep(DELAY_S)
            yield chunk({}, "stop")
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/v1/responses")
    async def responses(request: Request):
        body = await request.json()
        log("openai.responses", body)
        text = reply_for(body)
        model = body.get("model") or "gpt"
        if wants_plans_call(body):
            item = {"type": "function_call", "id": "fc_1", "call_id": "call_plans", "name": "request_plans",
                    "arguments": PLANS_ARGS, "status": "completed"}
            done = {
                "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": model,
                "output": [item],
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20,
                          "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
            }
            if not body.get("stream"):
                return JSONResponse(done)

            async def call_gen():
                seq = 0
                def ev(name, data):
                    nonlocal seq
                    data = {**data, "type": name, "sequence_number": seq}
                    seq += 1
                    return f"event: {name}\ndata: {json.dumps(data)}\n\n"
                yield ev("response.created", {"response": {**done, "status": "in_progress", "output": []}})
                yield ev("response.output_item.added", {"output_index": 0, "item": {**item, "arguments": "", "status": "in_progress"}})
                yield ev("response.function_call_arguments.delta", {"item_id": "fc_1", "output_index": 0, "delta": PLANS_ARGS})
                yield ev("response.function_call_arguments.done", {"item_id": "fc_1", "output_index": 0, "name": "request_plans", "arguments": PLANS_ARGS})
                yield ev("response.output_item.done", {"output_index": 0, "item": item})
                yield ev("response.completed", {"response": done})
            return StreamingResponse(call_gen(), media_type="text/event-stream")
        full = {
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": model,
            "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}],
            "usage": {"input_tokens": 10, "output_tokens": max(1, len(text) // 4), "total_tokens": 20,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        }
        if not body.get("stream"):
            return JSONResponse(full)

        async def gen():
            import asyncio
            seq = 0
            def ev(name, data):
                nonlocal seq
                data = {**data, "type": name, "sequence_number": seq}
                seq += 1
                return f"event: {name}\ndata: {json.dumps(data)}\n\n"
            yield ev("response.created", {"response": {**full, "status": "in_progress", "output": []}})
            yield ev("response.output_item.added", {"output_index": 0, "item": {"type": "message", "id": "msg_1", "status": "in_progress", "role": "assistant", "content": []}})
            yield ev("response.content_part.added", {"item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}})
            for piece in pieces(text):
                yield ev("response.output_text.delta", {"item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": piece})
                await asyncio.sleep(DELAY_S)
            yield ev("response.output_text.done", {"item_id": "msg_1", "output_index": 0, "content_index": 0, "text": text})
            yield ev("response.output_item.done", {"output_index": 0, "item": full["output"][0]})
            yield ev("response.completed", {"response": full})

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


def start_fake(port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(make_fake(), host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline and not server.started:
        time.sleep(0.05)
    assert server.started, "fake model server did not start"
    return server


# ── driver ──────────────────────────────────────────────────────────────────

def main() -> int:
    global DELAY_S, CHUNK
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-dir", default="backend")
    ap.add_argument("--python", default="")
    ap.add_argument("--scenario", choices=["both", "openai_only"], default="both")
    ap.add_argument("--model", default="gpt-6.2-sol")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--serve-fake", type=int, default=0, help="only run the fake model server on this port")
    ap.add_argument("--delay", type=float, default=DELAY_S, help="seconds between streamed pieces")
    ap.add_argument("--chunk", type=int, default=CHUNK, help="characters per streamed piece")
    args = ap.parse_args()
    DELAY_S, CHUNK = args.delay, args.chunk
    if args.serve_fake:
        server = start_fake(args.serve_fake)
        print(f"fake model server on {args.serve_fake}", flush=True)
        while True:
            time.sleep(3600)

    backend = Path(args.backend_dir).resolve()
    py = args.python or os.path.abspath("backend/.venv/bin/python")
    state = tempfile.mkdtemp(prefix="sai-planstream-")
    fake_port, app_port = free_port(), free_port()
    fake_url = f"http://127.0.0.1:{fake_port}"
    start_fake(fake_port)

    env = {
        **os.environ,
        "SURGICALAI_STATE_DIR": state,
        "ANTHROPIC_BASE_URL": fake_url,
        "OPENAI_BASE_URL": fake_url + "/v1",
        "PYTHONUNBUFFERED": "1",
    }
    env.pop("DATABASE_URL", None)
    log_path = Path(state) / "backend.log"
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"],
        cwd=str(backend), env=env, stdout=open(log_path, "w"), stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{app_port}"
    ok = False
    try:
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                if httpx.get(base + "/api/health", timeout=2).status_code == 200:
                    break
            except Exception:
                time.sleep(0.4)
        else:
            raise RuntimeError("backend did not start:\n" + log_path.read_text()[-2000:])

        c = httpx.Client(base_url=base, timeout=30)
        auth = c.post("/api/auth/setup", json={"username": "e2e", "password": "e2epass88", "email": "e@t.l"}).json()
        c.headers["Authorization"] = f"Bearer {auth['access_token']}"
        assert c.post("/api/settings/verify-key", json={"key": "sk-test-openai"}).status_code == 200, "openai key verify failed"
        if args.scenario == "both":
            r = c.post("/api/settings/verify-anthropic-key", json={"key": "sk-ant-test"})
            assert r.status_code == 200, f"anthropic key verify failed: {r.text}"
        c.post("/api/settings", json={"architect_model": args.model, "surgeon_model": args.model})

        sid = c.post("/api/chat/sessions", json={"title": "plan stream", "model": args.model}).json()["id"]
        r = c.post(f"/api/chat/{sid}/files", json={"filename": "a.py", "content": FILE_V1, "language": "python", "origin": "uploaded"})
        assert r.status_code == 200, r.text
        run_id = str(uuid.uuid4())
        seed = (
            "from services.task_planner import create_tasks\n"
            f"create_tasks({sid!r}, {run_id!r}, [{{'title': 'bump run', 'detail': 'make run return 2 using a local', "
            "'filename': 'a.py', 'symbol': 'run', 'source': 'plan', 'kind': 'code'}])\n"
        )
        subprocess.run([py, "-c", seed], cwd=str(backend), env=env, check=True)

        events: list[tuple[float, dict]] = []
        t0 = time.time()
        with httpx.Client(base_url=base, timeout=httpx.Timeout(300, connect=10), headers=c.headers) as sc:
            with sc.stream("POST", "/api/chat/plans/implement", json={"session_id": sid, "run_id": run_id}) as resp:
                assert resp.status_code == 200, resp.read()
                for line in resp.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        events.append((time.time() - t0, json.loads(line[6:])))
                    except Exception:
                        pass

        types: dict[str, int] = {}
        for _, ev in events:
            types[ev.get("type", "?")] = types.get(ev.get("type", "?"), 0) + 1
        print(f"\nmodel={args.model} scenario={args.scenario} backend={backend}")
        print("event counts:", json.dumps(dict(sorted(types.items())), indent=None))
        live = [(t, e) for t, e in events if e.get("type") == "edit_live"]
        ops = [e.get("op") for _, e in live]
        print(f"edit_live: {len(live)} events, ops={ops[:3]}...{ops[-3:] if ops else []}")
        deltas = [t for t, e in live if e.get("op") == "delta"]
        closes = [t for t, e in live if e.get("op") == "close"]
        results = [t for t, e in events if e.get("type") in ("plan_step_result", "build_edit")]
        if args.verbose:
            for t, e in events:
                print(f"  {t:6.2f}s {e.get('type')} {e.get('op', '')} {str(e.get('content', ''))[:80]!r}")
        print("fake model server requests:")
        for rq in requests_log:
            print(f"  {rq['kind']:20} model={rq['model']} stream={rq['stream']} tools={rq['has_tools']} edit_prompt={rq['edit']}")
        if deltas:
            print(f"first delta at {deltas[0]:.2f}s, last delta at {deltas[-1]:.2f}s, close at {closes[0]:.2f}s" if closes else f"deltas {deltas[0]:.2f}-{deltas[-1]:.2f}s, no close")
        ok = bool(deltas) and len(set(round(t, 1) for t in deltas)) > 3
        print("RESULT:", "LIVE STREAMING OK (many typing events spread over time)" if ok else "NO LIVE STREAMING (no spread-out edit_live deltas)")
        if not ok:
            print("backend log tail:\n" + log_path.read_text()[-1500:])
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
