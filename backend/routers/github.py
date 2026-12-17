"""GitHub integration router — PAT-based, per-user encrypted storage."""
import base64
import json
import uuid
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

try:
    from github import Github, GithubException, Auth
    PYGITHUB_AVAILABLE = True
except ImportError:
    PYGITHUB_AVAILABLE = False

from database import get_user_api_key, set_user_api_key, get_db_ctx, _dlog
from crypto_utils import encrypt_api_key, decrypt_api_key

router = APIRouter()


def _get_user_id(request: Request) -> str:
    return getattr(request.state, "user_id", "") or ""


def _get_github_client(user_id: str):
    if not PYGITHUB_AVAILABLE:
        raise HTTPException(status_code=500, detail="PyGithub not installed on server.")
    encrypted = get_user_api_key(user_id, "github")
    if not encrypted:
        raise HTTPException(
            status_code=401,
            detail="GitHub not connected. Add a Personal Access Token in Settings → GitHub."
        )
    pat = decrypt_api_key(encrypted)
    return Github(auth=Auth.Token(pat))


# ── Status ────────────────────────────────────────────────────────────────────

@router.get("/status")
def github_status(request: Request):
    user_id = _get_user_id(request)
    if not PYGITHUB_AVAILABLE:
        return {"connected": False, "error": "PyGithub not installed"}
    encrypted = get_user_api_key(user_id, "github")
    if not encrypted:
        return {"connected": False}
    try:
        pat = decrypt_api_key(encrypted)
        g = Github(auth=Auth.Token(pat))
        user = g.get_user()
        return {
            "connected": True,
            "username": user.login,
            "name": user.name or user.login,
            "avatar_url": user.avatar_url,
            "public_repos": user.public_repos,
        }
    except Exception:
        return {"connected": False}


# ── Connect / Disconnect ──────────────────────────────────────────────────────

class ConnectRequest(BaseModel):
    pat: str


@router.post("/connect")
def github_connect(body: ConnectRequest, request: Request):
    if not PYGITHUB_AVAILABLE:
        raise HTTPException(status_code=500, detail="PyGithub not installed on server.")
    user_id = _get_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        g = Github(auth=Auth.Token(body.pat.strip()))
        user = g.get_user()
        login = user.login
        avatar_url = user.avatar_url
    except GithubException as e:
        # GitHub uses 401 only when the credential itself is rejected.
        # A token that is valid but missing the repo scope gets 403 or 404,
        # so that case must not be described as a scope problem.
        # Stay on 400: the app session uses 401, and the client reloads on it.
        message = ""
        if isinstance(e.data, dict):
            message = str(e.data.get("message") or "")
        if e.status == 401:
            raise HTTPException(
                status_code=400,
                detail=(
                    "GitHub rejected this token "
                    f"({message or 'Bad credentials'}). "
                    "It is invalid, expired, or revoked. "
                    "Create a new token and paste that. "
                    "A missing repo scope is a different error."
                ),
            )
        raise HTTPException(status_code=400, detail=f"GitHub refused the token: {message or e.status}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Connection failed: {e}")

    encrypted = encrypt_api_key(body.pat.strip())
    set_user_api_key(user_id, "github", encrypted)
    return {"ok": True, "username": login, "avatar_url": avatar_url}


@router.delete("/disconnect")
def github_disconnect(request: Request):
    user_id = _get_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    set_user_api_key(user_id, "github", "")
    return {"ok": True}


# ── Repos ─────────────────────────────────────────────────────────────────────

@router.get("/repos")
def list_repos(request: Request):
    user_id = _get_user_id(request)
    g = _get_github_client(user_id)
    try:
        user = g.get_user()
        repos = []
        for repo in user.get_repos(sort="updated", direction="desc"):
            repos.append({
                "id": repo.id,
                "name": repo.name,
                "full_name": repo.full_name,
                "owner": repo.owner.login,
                "private": repo.private,
                "description": repo.description or "",
                "default_branch": repo.default_branch,
                "updated_at": repo.updated_at.isoformat() if repo.updated_at else None,
                "language": repo.language or "",
                "stars": repo.stargazers_count,
            })
            if len(repos) >= 100:
                break
        return {"repos": repos}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── Branches ──────────────────────────────────────────────────────────────────

@router.get("/repos/{owner}/{repo}/branches")
def list_branches(owner: str, repo: str, request: Request):
    user_id = _get_user_id(request)
    g = _get_github_client(user_id)
    try:
        r = g.get_repo(f"{owner}/{repo}")
        branches = [b.name for b in r.get_branches()]
        return {"branches": branches, "default": r.default_branch}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── File Tree ─────────────────────────────────────────────────────────────────

@router.get("/repos/{owner}/{repo}/tree")
def get_tree(
    owner: str,
    repo: str,
    request: Request,
    branch: str = "main",
    path: str = "",
):
    user_id = _get_user_id(request)
    g = _get_github_client(user_id)
    try:
        r = g.get_repo(f"{owner}/{repo}")
        contents = r.get_contents(path or "", ref=branch)
        if not isinstance(contents, list):
            contents = [contents]
        items = []
        for item in sorted(contents, key=lambda x: (0 if x.type == "dir" else 1, x.name.lower())):
            items.append({
                "name": item.name,
                "path": item.path,
                "type": item.type,
                "size": item.size or 0,
                "sha": item.sha,
            })
        return {"items": items, "path": path}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── Load Files into Session ───────────────────────────────────────────────────

class LoadFilesRequest(BaseModel):
    session_id: str
    owner: str
    repo: str
    branch: str
    paths: List[str]


# Directories skipped when recursively expanding a folder load — heavy build
# artifacts and dependency trees that should never be pulled into a session.
_SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", "out", "coverage",
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache",
    "venv", ".venv", "env", "__pycache__", ".mypy_cache", ".pytest_cache",
    ".cache", ".idea", ".vscode", "vendor", "target", ".gradle",
}
# Safety cap on how many files a single folder load can pull in.
_MAX_FOLDER_FILES = 300


def _expand_paths(repo, branch: str, paths: List[str]):
    """Expand directory paths into their full recursive set of file paths.

    Plain file paths pass through unchanged, so existing single-file loads
    behave exactly as before. Returns (file_paths, truncated).
    """
    out: List[str] = []
    seen = set()
    truncated = False

    def add(p: str):
        if p not in seen:
            seen.add(p)
            out.append(p)

    def walk(path: str):
        nonlocal truncated
        try:
            contents = repo.get_contents(path, ref=branch)
        except Exception:
            # Unresolvable here — treat as a literal path; the load loop
            # below will surface any real error for it.
            add(path)
            return
        if not isinstance(contents, list):
            add(contents.path)  # a single file
            return
        for item in contents:  # a directory listing
            if len(out) >= _MAX_FOLDER_FILES:
                truncated = True
                return
            if item.type == "dir":
                if item.name in _SKIP_DIRS:
                    continue
                walk(item.path)
            elif item.type == "file":
                add(item.path)

    for p in paths:
        if len(out) >= _MAX_FOLDER_FILES:
            truncated = True
            break
        walk(p)
    return out, truncated


def _fetch_and_store_file(r, path: str, body: "LoadFilesRequest", parser, lang_map: dict):
    """Fetch a single file from GitHub, parse it, and write it to the DB.

    Runs inside a thread — each call opens its own DB connection so there
    are no SQLite cross-thread sharing issues.
    Returns (file_dict, None) on success or (None, error_dict) on failure.
    """
    try:
        content_file = r.get_contents(path, ref=body.branch)
        raw = base64.b64decode(content_file.content).decode("utf-8", errors="replace")
        filename = content_file.name
        ext = Path(filename).suffix.lower()
        language = lang_map.get(ext, "plaintext")
        line_count = len(raw.splitlines())
        try:
            smap = parser.parse(raw, filename)
            symbol_count = len(smap.symbols)
        except Exception:
            symbol_count = 0

        github_meta = json.dumps({
            "owner": body.owner,
            "repo": body.repo,
            "branch": body.branch,
            "path": path,
            "sha": content_file.sha,
        })

        with get_db_ctx() as conn:
            existing = conn.execute(
                "SELECT id FROM session_files WHERE session_id = ? AND filename = ?",
                (body.session_id, filename)
            ).fetchone()

            if existing:
                file_id = existing["id"] if hasattr(existing, "__getitem__") else existing[0]
                updated = conn.execute(
                    "UPDATE session_files SET content = ?, language = ?, lines = ?, symbol_count = ?, github_meta = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND COALESCE(repo_path, '') = ''",
                    (raw, language, line_count, symbol_count, github_meta, file_id)
                )
                if not updated.rowcount:
                    raise ValueError("A local folder file already uses that name; nothing was replaced")
            else:
                file_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO session_files (id, session_id, filename, content, language, lines, symbol_count, file_type, github_meta, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'code', ?, CURRENT_TIMESTAMP)",
                    (file_id, body.session_id, filename, raw, language, line_count, symbol_count, github_meta)
                )
            conn.commit()

        return ({
            "id": file_id,
            "session_id": body.session_id,
            "filename": filename,
            "language": language,
            "lines": line_count,
            "symbol_count": symbol_count,
            "file_type": "code",
            "github_meta": github_meta,
            "updated_at": None,
            "created_at": None,
        }, None)
    except Exception as e:
        _dlog("github_fetch_and_store_file_failed", path=path, session_id=body.session_id, error=str(e))
        return (None, {"path": path, "error": str(e)})


@router.post("/load")
def load_files(body: LoadFilesRequest, request: Request):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from services.ast_parser import ASTParser

    user_id = _get_user_id(request)
    g = _get_github_client(user_id)
    parser = ASTParser()

    lang_map = {
        ".py": "python", ".js": "javascript", ".ts": "typescript",
        ".jsx": "javascriptreact", ".tsx": "typescriptreact",
        ".go": "go", ".rs": "rust", ".java": "java", ".cs": "csharp",
        ".cpp": "cpp", ".c": "c", ".h": "c", ".hpp": "cpp",
        ".html": "html", ".css": "css", ".json": "json",
        ".md": "markdown", ".sh": "bash", ".sql": "sql",
        ".toml": "toml", ".yaml": "yaml", ".yml": "yaml",
        ".rb": "ruby", ".php": "php", ".swift": "swift", ".kt": "kotlin",
    }

    try:
        r = g.get_repo(f"{body.owner}/{body.repo}")
        file_paths, truncated = _expand_paths(r, body.branch, body.paths)
        loaded = []
        errors = []

        # Fetch, parse, and store all files in parallel — each worker opens
        # its own DB connection so SQLite cross-thread sharing is not an issue.
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = {
                pool.submit(_fetch_and_store_file, r, path, body, parser, lang_map): path
                for path in file_paths
            }
            for future in as_completed(futures):
                file_dict, err = future.result()
                if file_dict:
                    loaded.append(file_dict)
                elif err:
                    errors.append(err)

        if loaded:
            try:
                from services.github_natural_tag import set_session_target_if_empty
                set_session_target_if_empty(body.session_id, body.owner, body.repo, body.branch)
            except Exception:
                pass

        return {"loaded": loaded, "errors": errors, "truncated": truncated}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── Commit Changes Back ───────────────────────────────────────────────────────

class CommitFile(BaseModel):
    session_file_id: str
    github_path: Optional[str] = None
    sha: Optional[str] = None


class CommitRequest(BaseModel):
    owner: str
    repo: str
    branch: str
    message: str
    files: List[CommitFile]
    create_pr: bool = False
    pr_title: Optional[str] = None
    pr_body: Optional[str] = None
    new_branch: Optional[str] = None


@router.post("/commit")
def commit_changes(body: CommitRequest, request: Request):
    user_id = _get_user_id(request)
    g = _get_github_client(user_id)

    try:
        r = g.get_repo(f"{body.owner}/{body.repo}")

        target_branch = body.branch
        if body.create_pr and body.new_branch:
            source = r.get_branch(body.branch)
            r.create_git_ref(f"refs/heads/{body.new_branch}", source.commit.sha)
            target_branch = body.new_branch

        committed_files = []
        for f in body.files:
            with get_db_ctx() as conn:
                row = conn.execute(
                    "SELECT content, github_meta FROM session_files WHERE id = ?",
                    (f.session_file_id,)
                ).fetchone()

            if not row:
                continue

            content = row["content"] if hasattr(row, "__getitem__") else row[0]
            github_meta_str = row["github_meta"] if hasattr(row, "__getitem__") else row[1]
            github_meta = json.loads(github_meta_str) if github_meta_str else {}

            github_path = f.github_path or github_meta.get("path", "")
            sha = f.sha or github_meta.get("sha", "")

            if not github_path:
                continue

            try:
                result = r.update_file(
                    path=github_path,
                    message=body.message,
                    content=content.encode("utf-8"),
                    sha=sha,
                    branch=target_branch,
                )
                new_sha = result["content"].sha if result.get("content") else sha
                updated_meta = {**github_meta, "sha": new_sha, "branch": target_branch}
                with get_db_ctx() as conn:
                    conn.execute(
                        "UPDATE session_files SET github_meta = ?, github_pushed_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (json.dumps(updated_meta), f.session_file_id)
                    )
                    conn.commit()
                committed_files.append(github_path)
            except Exception as ge:
                _dlog("github_commit_file_failed", github_path=github_path, error=str(ge))
                raise HTTPException(
                    status_code=400,
                    detail=f"GitHub error on {github_path}: {str(ge)}"
                )

        result_data: dict = {
            "ok": True,
            "committed": committed_files,
            "branch": target_branch,
            "commit_url": f"https://github.com/{body.owner}/{body.repo}/commits/{target_branch}",
        }

        if body.create_pr and body.new_branch:
            pr = r.create_pull(
                title=body.pr_title or body.message,
                body=body.pr_body or f"Changes via SurgicalAI\n\n{body.message}",
                head=target_branch,
                base=body.branch,
            )
            result_data["pr_url"] = pr.html_url
            result_data["pr_number"] = pr.number

        return result_data

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
