"""
SurgicalAI — Local AI coding assistant.
FastAPI app entry point.
"""
import os
from pathlib import Path
import re as _re
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from database import init_db
from auth_utils import decode_token
from services.presence import touch as _presence_touch
from middleware.rate_limiter import check_rate_limit
from routers import settings, chat, files, surgical, git, context, session_files, github as github_router
from routers import vercel as vercel_router
from routers import aws as aws_router
from routers import railway as railway_router
from routers import datalab as datalab_router
from routers import debug as debug_router
from routers import auth as auth_router
from routers import linear as linear_router
from routers import deploy as deploy_router
from routers import deploy_watch as deploy_watch_router
from routers import tests as tests_router
from routers import tasks as tasks_router
from routers import images as images_router
from routers import runs as runs_router
from routers import github_app as github_app_router
from routers import inapp_browser as inapp_browser_router
from routers import mcp as mcp_router
from routers import repositories as repositories_router
from routers import voice as voice_router

app = FastAPI(
    title="SurgicalAI",
    description="Local AI coding assistant with surgical precision",
    version="3.9.0"
)

# CORS — allow local dev + any cloud origins set via ALLOWED_ORIGINS env var
_cors_extra = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
_cors_origins = ["http://localhost:5173", "http://localhost:3000", "http://127.0.0.1:5173"] + _cors_extra
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── JWT Auth Middleware ───────────────────────────────────────────────────────
# Paths that do NOT require a token
_OPEN_PATHS = {
    "/api/health",
    "/api/auth/login",
    "/api/auth/setup",
    "/api/auth/setup-required",
    # GitHub App's own "Setup URL" — GitHub's browser redirect lands here
    # directly after install with no Authorization header possible. Identity
    # is carried instead via a short-lived signed state token verified inside
    # the handler itself (see routers/github_app.py _verify_install_state).
    "/api/github-app/setup",
    "/api/github-app/callback",
}

# Path patterns that bypass auth (used for iframe-loaded preview resources
# where the browser cannot attach an Authorization header).
# Safety: relies on session_id + file_id both being unguessable UUIDs.
_OPEN_PATH_PATTERNS = [
    _re.compile(r"^/api/chat/[\w-]+/files/[\w-]+/preview$"),
]

def _get_cors_headers(request: Request) -> dict:
    """
    Auth middleware runs OUTSIDE CORSMiddleware (added later = outermost).
    So 401 responses need CORS headers added manually, otherwise the browser
    sees a network error instead of a clean 401.
    """
    origin = request.headers.get("origin", "")
    if not origin:
        return {}
    extra = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
    allowed_list = ["http://localhost:5173", "http://localhost:3000", "http://127.0.0.1:5173"] + extra
    if origin in allowed_list or _re.match(r"https://.*\.vercel\.app", origin):
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return {}

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path

    # Always pass: CORS preflight, static frontend, open API paths
    if request.method == "OPTIONS":
        return await call_next(request)
    if not path.startswith("/api/"):
        return await call_next(request)
    if path in _OPEN_PATHS:
        return await call_next(request)
    if any(p.match(path) for p in _OPEN_PATH_PATTERNS):
        return await call_next(request)

    # Extract Bearer token, falling back to ?token= query param
    # (allows browser direct-links like debug log download)
    auth_header = request.headers.get("Authorization", "")
    token = auth_header.removeprefix("Bearer ").strip()
    if not token:
        token = request.query_params.get("token", "")

    if not token:
        return JSONResponse(
            status_code=401,
            content={"detail": "Not authenticated"},
            headers=_get_cors_headers(request),
        )

    try:
        payload = decode_token(token)
        request.state.user_id = payload["sub"]
        request.state.username = payload.get("username", "")
        request.state.is_admin = bool(payload.get("is_admin", False))
    except Exception:
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or expired token"},
            headers=_get_cors_headers(request),
        )

    # ── Presence tracking (in-memory, zero overhead) ──────────────────────
    try:
        _presence_touch(request.state.user_id, request.state.username, path)
    except Exception:
        pass  # never break auth over presence

    # ── Per-user rate limiting (after auth, before routing) ────────────────
    rate_resp = check_rate_limit(request.state.user_id, path, _get_cors_headers(request))
    if rate_resp:
        return rate_resp

    return await call_next(request)


# ─── Routers ──────────────────────────────────────────────────────────────────
app.include_router(auth_router.router, prefix="/api/auth", tags=["auth"])
app.include_router(settings.router, prefix="/api/settings", tags=["settings"])
app.include_router(chat.router, prefix="/api/chat", tags=["chat"])
from routers import context_usage as context_usage_router
app.include_router(context_usage_router.router, prefix="/api/chat", tags=["context-usage"])
from routers import prompt_engineer
app.include_router(prompt_engineer.router, prefix="/api/chat", tags=["prompt-engineer"])
app.include_router(files.router, prefix="/api/files", tags=["files"])
app.include_router(surgical.router, prefix="/api/surgical", tags=["surgical"])
app.include_router(git.router, prefix="/api/git", tags=["git"])
app.include_router(context.router, prefix="/api/context", tags=["context"])
app.include_router(session_files.router, prefix="/api/chat", tags=["session-files"])
app.include_router(github_router.router, prefix="/api/github", tags=["github"])
app.include_router(github_app_router.router, prefix="/api/github-app", tags=["github-app"])
app.include_router(vercel_router.router, prefix="/api/vercel", tags=["vercel"])
app.include_router(aws_router.router, prefix="/api/aws", tags=["aws"])
app.include_router(railway_router.router, prefix="/api/railway", tags=["railway"])
app.include_router(linear_router.router, prefix="/api/linear", tags=["linear"])
app.include_router(deploy_router.router, prefix="/api/deploy", tags=["deploy"])
app.include_router(deploy_watch_router.router, prefix="/api/deploy-watch", tags=["deploy-watch"])
app.include_router(tests_router.router, prefix="/api/tests", tags=["tests"])
app.include_router(tasks_router.router, prefix="/api/tasks", tags=["tasks"])
app.include_router(images_router.router, prefix="/api/images", tags=["images"])
app.include_router(runs_router.router, prefix="/api/runs", tags=["runs"])
app.include_router(datalab_router.router, prefix="/api/datalab", tags=["datalab"])
app.include_router(inapp_browser_router.router, prefix="/api/browser", tags=["browser"])
app.include_router(mcp_router.router, prefix="/api/mcp", tags=["mcp"])
app.include_router(repositories_router.router, prefix="/api/repositories", tags=["repositories"])
app.include_router(voice_router.router, prefix="/api/voice", tags=["voice"])
from routers import processes as processes_router
app.include_router(processes_router.router, prefix="/api/processes", tags=["processes"])
from routers import preview_project as preview_project_router
app.include_router(preview_project_router.router, prefix="/api/preview/project", tags=["preview-project"])
from routers import browser_agent as browser_agent_router
app.include_router(browser_agent_router.router, prefix="/api/browser-agent", tags=["browser-agent"])
app.include_router(debug_router.router)
from routers import usage as usage_router
app.include_router(usage_router.router, prefix="/api/usage", tags=["usage"])


@app.on_event("shutdown")
def shutdown_local_models():
    from services.offline.bundled_ollama import stop
    stop()


@app.on_event("startup")
async def startup():
    init_db()
    try:
        from database import get_setting as _gs_ollama
        from services.offline.offline_flag import sync_offline_flag
        from services.offline.bundled_ollama import ensure_started, kill_leftovers
        sync_offline_flag()
        kill_leftovers()  # an Ollama an earlier run left inside this app
        if ((_gs_ollama("ollama_enabled", "false") or "").lower() == "true"
                or _gs_ollama("architect_model", "").startswith("ollama:")):
            from services.offline.offline_client import ollama_connect_url
            ensure_started(ollama_connect_url(_gs_ollama("ollama_base_url", "http://localhost:11434")), wait_s=2)
    except Exception:
        pass
    try:
        from services.usage_meter import install as _usage_install
        _usage_install()
    except Exception as _usage_err:
        import logging
        logging.getLogger("main").warning("usage_meter install failed: %s", _usage_err)
    try:
        # OpenAI publishes shutdown dates; the app hardcodes some ids (QA, memory, summaries, web
        # search) and users can pick others. Say so loudly while there is still time to migrate.
        import logging
        from database import get_setting as _gs
        from services.openai_model_caps import lifecycle_warnings
        _ids = ["gpt-4.1", "gpt-4.1-mini"] + [
            _gs(k, "") for k in ("architect_model", "surgeon_model", "qa_model", "chat_model")
        ]
        for _w in lifecycle_warnings(_ids):
            logging.getLogger("main").warning("OpenAI model lifecycle: %s", _w)
    except Exception:
        pass
    import asyncio as _asyncio
    import time as _time

    async def _watch_loop_lag():
        """Log when the event loop runs more than 250ms late.

        The 20-46s dead start happens before the first SSE byte. This says
        whether the loop itself was blocked.
        """
        while True:
            started = _time.monotonic()
            await _asyncio.sleep(0.1)
            late = _time.monotonic() - started - 0.1
            if late < 0.25:
                continue
            queued = None
            try:
                executor = _asyncio.get_running_loop()._default_executor
                work = getattr(executor, "_work_queue", None)
                if work is not None:
                    queued = work.qsize()
            except Exception:
                queued = None
            try:
                from services.pipeline import _dlog
                _dlog("event_loop_lag", late_ms=round(late * 1000), thread_queue=queued)
            except Exception:
                pass

    _asyncio.get_running_loop().create_task(_watch_loop_lag())
    try:
        from services.build_supervisor import recover_orphaned_plan_runs
        await recover_orphaned_plan_runs()
    except Exception:
        pass
    try:
        from services.process_manager import sweep_orphans
        sweep_orphans()
        from services.preview_proposal import remove_all_shadows
        remove_all_shadows()
    except Exception:
        pass
    print("🚀 SurgicalAI backend running")


@app.on_event("shutdown")
async def shutdown():
    try:
        from services.process_manager import shutdown as _process_shutdown
        _process_shutdown()
    except Exception:
        pass
    try:
        from services.usage_meter import shutdown as _usage_shutdown
        _usage_shutdown()
    except Exception:
        pass


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "3.9.0"}


# Serve React frontend (built files)
FRONTEND_DIST = Path(__file__).parent.parent / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")

    @app.get("/{full_path:path}")
    async def serve_frontend(full_path: str):
        # Root-level build assets (brand artwork, favicons, manifest.json, etc.)
        # live at dist/<name>, not under dist/assets/ — only the latter is
        # StaticFiles-mounted above. Without this check, every request for
        # one of those files fell through to this catch-all and got back
        # index.html's bytes instead (200 OK, wrong content — browsers then
        # show a broken-image icon since it isn't valid image data). Serve
        # the real file when it exists in the build output; only fall back
        # to index.html for actual SPA client routes. `.resolve()` + parent
        # check prevents a `../`-style full_path from escaping FRONTEND_DIST.
        # Responses carry Cache-Control: no-cache so an app update shows the
        # new screen at once (see services/frontend_files.py).
        from services.frontend_files import frontend_response
        return frontend_response(FRONTEND_DIST, full_path)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
