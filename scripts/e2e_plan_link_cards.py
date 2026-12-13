#!/usr/bin/env python3
"""Plans lookup against a REAL backend process and a FAKE model server.

For every mode (ask, plan, edit, agent) and every model family it runs
"find my billing plan". The fake model asks for the plans tool once, then
answers in words with NO link. The app must still report the plan so the UI can
draw an Open plan card: a tool_activity end event with plans[0].id, the same hit
saved with the message (GET messages -> _tools), and in Plan mode no fence retry.

Usage (from repo root):
  backend/.venv/bin/python scripts/e2e_plan_link_cards.py [--models gpt-6.2-sol,claude-sonnet-5-5]
      [--modes ask,plan,edit,agent] [--backend-dir backend]
Exit code 0 when every combination passes.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

_spec = importlib.util.spec_from_file_location("e2e_plan_stream", Path(__file__).with_name("e2e_plan_stream.py"))
base_e2e = importlib.util.module_from_spec(_spec)
sys.modules["e2e_plan_stream"] = base_e2e
_spec.loader.exec_module(base_e2e)

PLAN_TITLE = "Billing retries"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-dir", default="backend")
    ap.add_argument("--python", default="")
    ap.add_argument("--models", default="gpt-6.2-sol,claude-sonnet-5-5")
    ap.add_argument("--modes", default="ask,plan,edit,agent")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    backend = Path(args.backend_dir).resolve()
    py = args.python or os.path.abspath("backend/.venv/bin/python")
    state = tempfile.mkdtemp(prefix="sai-plancards-")
    fake_port, app_port = base_e2e.free_port(), base_e2e.free_port()
    fake_url = f"http://127.0.0.1:{fake_port}"
    base_e2e.start_fake(fake_port)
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
    failures: list[str] = []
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
        assert c.post("/api/settings/verify-key", json={"key": "sk-test-openai"}).status_code == 200
        assert c.post("/api/settings/verify-anthropic-key", json={"key": "sk-ant-test"}).status_code == 200

        plan_id = str(uuid.uuid4())
        seed = (
            "from database import get_db_ctx\n"
            "with get_db_ctx() as conn:\n"
            "    uid = conn.execute(\"SELECT id FROM users WHERE username='e2e'\").fetchone()[0]\n"
            "    sid = 'seed-' + %r\n"
            "    conn.execute('INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)', (sid, 'Billing work', uid))\n"
            "    conn.execute('INSERT INTO session_plans (id, session_id, user_id, title, markdown, version) VALUES (?, ?, ?, ?, ?, 1)',\n"
            "                 (%r, sid, uid, %r, '# Billing retries\\n\\n- [ ] retry failed webhooks\\n'))\n"
            "    conn.commit()\n"
        ) % (plan_id[:8], plan_id, PLAN_TITLE)
        subprocess.run([py, "-c", seed], cwd=str(backend), env=env, check=True)

        for model in [m for m in args.models.split(",") if m]:
            c.post("/api/settings", json={"architect_model": model, "surgeon_model": model})
            for mode in [m for m in args.modes.split(",") if m]:
                label = f"{model} / {mode}"
                sid = c.post("/api/chat/sessions", json={"title": f"lookup {mode}", "model": model}).json()["id"]
                events = []
                with httpx.Client(base_url=base, timeout=httpx.Timeout(180, connect=10), headers=c.headers) as sc:
                    with sc.stream("POST", "/api/chat/smart-stream",
                                   json={"session_id": sid, "message": "find my billing plan", "mode": mode}) as resp:
                        if resp.status_code != 200:
                            failures.append(f"{label}: HTTP {resp.status_code} {resp.read()[:200]!r}")
                            continue
                        for line in resp.iter_lines():
                            if line.startswith("data: "):
                                try:
                                    events.append(json.loads(line[6:]))
                                except Exception:
                                    pass
                acts = [e for e in events if e.get("type") == "tool_activity"]
                ends = [e for e in acts if e.get("phase") == "end" and e.get("plans")]
                text = "".join(e.get("content", "") for e in events if e.get("type") == "token")
                problems = []
                if not any(e.get("phase") == "start" and e.get("kind") == "plans" for e in acts):
                    problems.append("no plans tool row started")
                if not ends or ends[0]["plans"][0]["id"] != plan_id:
                    problems.append("tool row did not end with the plan hit")
                if any(e.get("type") == "error" for e in events):
                    problems.append("error event: " + str(next(e for e in events if e.get("type") == "error"))[:200])
                if "#plan/" in text:
                    problems.append("reply carried a link (test needs the link-free path)")
                if mode == "plan":
                    if any(e.get("type") == "plan_missing" for e in events):
                        problems.append("plan_missing was sent")
                    if any("implementation_plan fence" in str(e.get("content", "")) for e in events):
                        problems.append("router asked for a plan fence")
                if not events or events[-1].get("type") != "done":
                    problems.append("stream did not end with done")
                msgs = c.get(f"/api/chat/sessions/{sid}/messages").json()
                assistants = [m for m in msgs if m.get("role") == "assistant"]
                saved = [r for m in assistants for r in (m.get("_tools") or []) if r.get("kind") == "plans"]
                if not saved or not saved[0].get("plans") or saved[0]["plans"][0]["id"] != plan_id:
                    problems.append("saved message has no plans hit in _tools")
                status = "PASS" if not problems else "FAIL"
                print(f"{status} {label}: reply={text.strip()[:60]!r}" + ("" if not problems else " :: " + "; ".join(problems)))
                if args.verbose:
                    for e in events:
                        print("   ", {k: (str(v)[:70]) for k, v in e.items()})
                if problems:
                    failures.append(label)
        print("RESULT:", "ALL PASS" if not failures else "FAILED: " + ", ".join(failures))
        if failures:
            print("backend log tail:\n" + log_path.read_text()[-1500:])
        return 0 if not failures else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
