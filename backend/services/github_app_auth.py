"""
github_app_auth.py — GitHub App authentication (new, additive, flag-gated).

Wraps PyGithub's Auth.AppAuth / GithubIntegration so callers never touch raw
JWTs or private keys directly. Each call gets a short-lived, auto-refreshing
installation token scoped ONLY to the repos that one specific installation
was granted — never a long-lived, full-account secret like the legacy PAT.

Multi-tenant safety: this app is registered ONCE (App ID / Client ID /
private key are platform-level env vars, never per-user). Hundreds of users
can each install the app independently on their own GitHub account/org;
every installation gets its own installation_id, and a token minted for one
installation_id can never reach another installation's repos.

Env vars required (set once by the platform operator, e.g. in Railway):
  GITHUB_APP_ID           - numeric App ID
  GITHUB_APP_PRIVATE_KEY  - full contents of the .pem private key
  GITHUB_APP_CLIENT_ID    - app client id (not used for JWT auth, kept for
                            future "login with GitHub" / app-user-auth flows)

Legacy PAT flow (routers/github.py) is completely untouched by this file.
"""
import os
import time
from typing import Iterator, Optional

from database import _dlog

try:
    from github import Auth, Github, GithubIntegration
    PYGITHUB_AVAILABLE = True
except ImportError:
    PYGITHUB_AVAILABLE = False

# Public identifier of the SurgicalAI GitHub App. It is not a secret: it is the
# value GitHub shows on the App page and the one device sign-in sends. The
# private key is the secret, and it never ships in the Mac app.
DEFAULT_GITHUB_APP_CLIENT_ID = "Iv23likrNSEOUQDUPD4A"

# user_api_keys.key_type for the GitHub App user access token (device sign-in).
DEVICE_TOKEN_KEY = "github_app_user"


def get_client_id() -> str:
    return (os.getenv("GITHUB_APP_CLIENT_ID", "") or "").strip() or DEFAULT_GITHUB_APP_CLIENT_ID


def _app_key_configured() -> bool:
    """The platform App credentials (hosted server, or a developer machine)."""
    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    private_key = os.getenv("GITHUB_APP_PRIVATE_KEY", "").strip()
    return bool(PYGITHUB_AVAILABLE and app_id and private_key)


def is_device_mode() -> bool:
    """Keyless sign-in: no App private key here, so this machine signs in to
    GitHub with the device flow and acts with the user's own App token.

    Only on a local (SQLite) install. A hosted server without the key stays off.
    """
    try:
        from database import USE_POSTGRES
        return bool(PYGITHUB_AVAILABLE and not _app_key_configured() and not USE_POSTGRES and get_client_id())
    except Exception:
        return False


def is_github_app_configured() -> bool:
    """True when the App can be used here: either the platform credentials are
    present, or this is a local install that can use device sign-in.
    Never raises."""
    try:
        keyed = _app_key_configured()
        device = False if keyed else is_device_mode()
        _dlog("github_app_configured_check",
              pygithub_available=PYGITHUB_AVAILABLE,
              keyed=keyed, device=device,
              configured=bool(keyed or device))
        return bool(keyed or device)
    except Exception as e:
        _dlog("github_app_configured_check_error", error=str(e))
        return False


def get_app_slug() -> str:
    """App slug used to build the GitHub-hosted install URL. Falls back to
    a sane default if not explicitly set via env var."""
    slug = os.getenv("GITHUB_APP_SLUG", "surgical-ai-github").strip()
    _dlog("github_app_slug_resolved", slug=slug)
    return slug


def _get_app_auth():
    """Build an Auth.AppAuth instance from env vars. Raises if not
    configured — callers must check is_github_app_configured() first for
    graceful user-facing errors."""
    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    private_key = os.getenv("GITHUB_APP_PRIVATE_KEY", "").strip()
    if not app_id or not private_key:
        _dlog("github_app_auth_missing_env", has_app_id=bool(app_id), has_private_key=bool(private_key))
        raise RuntimeError("GitHub App is not configured on this server (missing App ID or private key).")
    try:
        # Private keys pasted into env vars sometimes have literal "\n"
        # instead of real newlines (common Railway/Heroku gotcha) — normalize.
        if "\\n" in private_key and "\n" not in private_key:
            private_key = private_key.replace("\\n", "\n")
        # app_id MUST stay a string: PyJWT >= 2.10 raises
        # "Issuer (iss) must be a string." on int (PyJWT is unpinned, so
        # Railway installs the strict version). Verified live against the
        # real app on PyGithub 2.3.0.
        auth = Auth.AppAuth(app_id, private_key)
        _dlog("github_app_auth_built", app_id=app_id)
        return auth
    except Exception as e:
        _dlog("github_app_auth_build_failed", error=str(e))
        raise


def get_installation_client(installation_id: str, token_permissions: Optional[dict] = None) -> "Github":
    """Return a github.Github client scoped to one specific installation.

    The returned client's token auto-refreshes (PyGithub handles this
    internally via AppInstallationAuth) — callers do not need to worry
    about expiry. Every call through this client can only touch the repos
    that installation_id was granted at install time.
    """
    if not PYGITHUB_AVAILABLE:
        _dlog("github_app_client_pygithub_missing", installation_id=installation_id)
        raise RuntimeError("PyGithub not installed on server.")
    if is_device_mode():
        token = user_token_for_installation(installation_id)
        if not token:
            raise RuntimeError("GitHub is not signed in. Connect GitHub in Settings.")
        _dlog("github_app_device_client_ok", installation_id=installation_id)
        return Github(auth=Auth.Token(token))
    try:
        app_auth = _get_app_auth()
        install_auth = app_auth.get_installation_auth(int(installation_id), token_permissions)
        client = Github(auth=install_auth)
        _dlog("github_app_installation_client_ok", installation_id=installation_id)
        return client
    except Exception as e:
        _dlog("github_app_installation_client_failed", installation_id=installation_id, error=str(e))
        raise


def get_integration() -> "GithubIntegration":
    """Return a GithubIntegration instance for app-level calls (e.g. looking
    up installation account info right after a user installs)."""
    if not PYGITHUB_AVAILABLE:
        _dlog("github_app_integration_pygithub_missing")
        raise RuntimeError("PyGithub not installed on server.")
    if is_device_mode():
        return _DeviceIntegration()  # type: ignore[return-value]
    app_auth = _get_app_auth()
    integration = GithubIntegration(auth=app_auth)
    _dlog("github_app_integration_ok")
    return integration


def installation_repositories(installation_id: str):
    """Full names this installation can access.

    None means the installation is granted every repository on the account.
    A list means only those repositories were selected.
    """
    installation = get_integration().get_app_installation(int(installation_id))
    raw = installation.raw_data if isinstance(getattr(installation, "raw_data", None), dict) else {}
    if raw.get("repository_selection") == "all":
        return None
    names = []
    for repo in installation.get_repos():
        full = getattr(repo, "full_name", "") or ""
        if full:
            names.append(full)
    return names


def installation_permissions(installation_id: str) -> dict:
    """The GitHub App grant on this installation. This is what GitHub enforces.

    The local permission_tier setting only says what SurgicalAI is willing to
    do. An installation can be stored as read_write while GitHub still has
    Contents set to read.
    """
    integration = get_integration()
    installation = integration.get_app_installation(int(installation_id))
    raw = installation.raw_data if isinstance(getattr(installation, "raw_data", None), dict) else {}
    perms = raw.get("permissions") or {}
    return dict(perms) if isinstance(perms, dict) else {}


def get_installation_account_info(installation_id: str) -> dict:
    """Fetch the account (user/org) an installation belongs to, plus repo
    selection info. Used right after the install callback to record a
    human-readable label for the connection. Degrades to a minimal dict on
    any failure — never raises, since this is best-effort display data."""
    try:
        integration = get_integration()
        installation = integration.get_app_installation(int(installation_id))
        account_login = getattr(installation.raw_data.get("account", {}), "get", lambda *_: None)("login") \
            if isinstance(installation.raw_data.get("account"), dict) else None
        repo_selection = installation.raw_data.get("repository_selection", "selected")
        info = {
            "installation_id": str(installation_id),
            "account_login": account_login or "unknown",
            "repository_selection": repo_selection,
        }
        _dlog("github_app_installation_info_ok", **info)
        return info
    except Exception as e:
        _dlog("github_app_installation_info_failed", installation_id=installation_id, error=str(e))
        return {"installation_id": str(installation_id), "account_login": "unknown", "repository_selection": "unknown"}


# ── Device sign-in (keyless, local installs) ─────────────────────────────────
#
# The App private key cannot ship in the Mac app. GitHub's device flow needs
# only the public client id: the user approves a short code on github.com and
# this machine receives a user access token for the App. That token can reach
# only repositories where the App is installed, and only with the permissions
# the App was granted. It is stored encrypted, like the legacy personal token.

_API = "https://api.github.com"
_INSTALL_CACHE: dict[str, tuple[float, list]] = {}
_INSTALL_CACHE_TTL = 20.0


def _gh_headers(token: str = "") -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "SurgicalAI",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _gh_get(token: str, path: str, params: Optional[dict] = None) -> dict:
    import requests
    resp = requests.get(f"{_API}{path}", headers=_gh_headers(token), params=params, timeout=20)
    resp.raise_for_status()
    return resp.json()


def device_start() -> dict:
    """Ask GitHub for a device code. Returns the fields the UI needs plus the
    device_code, which the caller keeps server-side."""
    import requests
    resp = requests.post(
        "https://github.com/login/device/code",
        data={"client_id": get_client_id()},
        headers={"Accept": "application/json", "User-Agent": "SurgicalAI"},
        timeout=20,
    )
    data = resp.json() if resp.content else {}
    if resp.status_code != 200 or not data.get("device_code"):
        err = data.get("error_description") or data.get("error") or f"HTTP {resp.status_code}"
        _dlog("github_device_start_failed", error=str(err))
        raise RuntimeError(f"GitHub did not start sign-in: {err}")
    _dlog("github_device_start_ok", expires_in=data.get("expires_in"))
    return data


def device_poll(device_code: str) -> dict:
    """One poll of the device flow.

    Returns {"status": "ok", "token": str} or
    {"status": "pending" | "slow_down" | "expired" | "denied" | "error", ...}.
    """
    import requests
    resp = requests.post(
        "https://github.com/login/oauth/access_token",
        data={
            "client_id": get_client_id(),
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        },
        headers={"Accept": "application/json", "User-Agent": "SurgicalAI"},
        timeout=20,
    )
    data = resp.json() if resp.content else {}
    token = data.get("access_token")
    if token:
        return {"status": "ok", "token": token}
    err = data.get("error") or ""
    if err == "authorization_pending":
        return {"status": "pending"}
    if err == "slow_down":
        return {"status": "slow_down", "interval": data.get("interval")}
    if err == "expired_token":
        return {"status": "expired"}
    if err == "access_denied":
        return {"status": "denied"}
    if err == "device_flow_disabled":
        return {"status": "error", "message": "Device sign-in is turned off for the GitHub App. Enable Device Flow in the App settings."}
    return {"status": "error", "message": str(data.get("error_description") or err or f"HTTP {resp.status_code}")}


def save_device_token(user_id: str, token: str) -> None:
    from crypto_utils import encrypt_api_key
    from database import set_user_api_key
    set_user_api_key(user_id, DEVICE_TOKEN_KEY, encrypt_api_key(token))
    _dlog("github_device_token_saved", user_id=user_id)


def device_token_for_user(user_id: str) -> str:
    try:
        from crypto_utils import decrypt_api_key
        from database import get_user_api_key
        enc = get_user_api_key(user_id, DEVICE_TOKEN_KEY)
        return decrypt_api_key(enc) if enc else ""
    except Exception:
        return ""


def clear_device_token(user_id: str) -> None:
    from database import set_user_api_key
    set_user_api_key(user_id, DEVICE_TOKEN_KEY, "")
    _INSTALL_CACHE.clear()
    _dlog("github_device_token_cleared", user_id=user_id)


def user_token_for_installation(installation_id: str) -> str:
    """The signed-in user's token for a linked installation, or ''."""
    try:
        from database import get_db_ctx
        with get_db_ctx() as conn:
            rows = conn.execute(
                "SELECT user_id FROM github_app_installations WHERE installation_id = ?",
                (str(installation_id),),
            ).fetchall()
        for row in rows:
            uid = row["user_id"] if hasattr(row, "keys") else row[0]
            token = device_token_for_user(uid)
            if token:
                return token
    except Exception as e:
        _dlog("github_device_token_lookup_failed", installation_id=str(installation_id), error=str(e))
    return ""


def list_user_installations(token: str, fresh: bool = False) -> list:
    """Raw installations of the App that this user can access (GET /user/installations)."""
    now = time.time()
    hit = _INSTALL_CACHE.get(token)
    if hit and not fresh and now - hit[0] < _INSTALL_CACHE_TTL:
        return hit[1]
    out: list = []
    page = 1
    while page <= 10:
        data = _gh_get(token, "/user/installations", {"per_page": 100, "page": page})
        items = data.get("installations") or []
        out.extend(items)
        if len(items) < 100:
            break
        page += 1
    _INSTALL_CACHE[token] = (now, out)
    return out


def sync_device_installations(user_id: str, token: str) -> list:
    """Make the local installation rows match what GitHub says this user can reach.

    New installations arrive read-only. A tier the user already chose is kept.
    Rows for installations GitHub no longer shows are removed.
    """
    from database import (
        delete_github_app_installation, list_github_app_installations,
        save_github_app_installation,
    )
    remote = list_user_installations(token, fresh=True)
    seen: set[str] = set()
    for raw in remote:
        iid = str(raw.get("id") or "")
        login = ((raw.get("account") or {}).get("login")) or "unknown"
        if not iid:
            continue
        seen.add(iid)
        save_github_app_installation(user_id=user_id, installation_id=iid, account_login=login)
    for row in list_github_app_installations(user_id):
        if str(row.get("installation_id")) not in seen:
            delete_github_app_installation(user_id, str(row.get("installation_id")))
    _dlog("github_device_installations_synced", user_id=user_id, count=len(seen))
    return list_github_app_installations(user_id)


class _DeviceInstallation:
    """Looks like PyGithub's Installation for the two things callers use:
    raw_data (permissions, repository_selection, account) and get_repos()."""

    def __init__(self, token: str, raw: dict):
        self._token = token
        self.raw_data = raw
        self.id = raw.get("id")

    def get_repos(self) -> Iterator:
        from github.Repository import Repository
        client = Github(auth=Auth.Token(self._token))
        page = 1
        while page <= 20:
            data = _gh_get(
                self._token, f"/user/installations/{self.id}/repositories",
                {"per_page": 100, "page": page},
            )
            repos = data.get("repositories") or []
            for raw in repos:
                yield client.create_from_raw_data(Repository, raw)
            if len(repos) < 100:
                break
            page += 1


class _DeviceIntegration:
    """Stands in for GithubIntegration on a keyless install."""

    def get_app_installation(self, installation_id: int) -> _DeviceInstallation:
        token = user_token_for_installation(str(installation_id))
        if not token:
            raise RuntimeError("GitHub is not signed in. Connect GitHub in Settings.")
        for raw in list_user_installations(token):
            if int(raw.get("id") or 0) == int(installation_id):
                return _DeviceInstallation(token, raw)
        raise RuntimeError("This GitHub sign-in cannot see that installation.")
