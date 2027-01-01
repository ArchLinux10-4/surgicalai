"""Local Mac actions for the SurgicalAI host helper.

Plain functions so tests can call them without a socket. Python 3.9 compatible:
the LaunchAgent runs the system interpreter.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.parse import urlparse

MAX_BODY_BYTES = 1024 * 1024
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_OUTPUT_CHARS = 32_000  # kept so an older caller still imports; exec no longer cuts here
MAX_LIST_ENTRIES = 500
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
HARD_CEILING = 4 * 1024 * 1024
TRUNC_NOTE = "[output truncated at 32000 characters]"

_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1", "host.docker.internal")
_LOOPBACK_ORIGINS = ("127.0.0.1", "localhost", "::1", "host.docker.internal")
_DENY_EXE = {"sudo", "su", "doas"}
_SHELLS = {"bash", "zsh", "sh"}
_WRITERS = {
    "rm", "mv", "cp", "tee", "install", "chmod", "chown", "ln", "touch",
    "mkdir", "rmdir", "unlink", "trash",
}
_PROTECTED_MARKERS = ("/.ssh", "/.gnupg", "/.aws", "/Library/Keychains")
_PATH_CACHE = {"value": ""}


def content_sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def protected_roots():
    home = os.path.expanduser("~")
    names = (".ssh", ".gnupg", ".aws", os.path.join("Library", "Keychains"))
    roots = []
    for name in names:
        roots.append(os.path.realpath(os.path.join(home, name)))
    return roots


def path_is_protected(path):
    if not path:
        return False
    raw = os.path.expanduser(str(path))
    if not os.path.isabs(raw):
        raw = os.path.abspath(raw)
    resolved = os.path.realpath(raw)
    for root in protected_roots():
        if resolved == root or resolved.startswith(root + os.sep):
            return True
    return False


def deny_reason(argv, allow_protected=False):
    """Second line of defense. Returns a short reason, or None.

    ``allow_protected`` is sent only after the user approved the card.
    """
    if not argv:
        return "empty command"
    exe = os.path.basename(str(argv[0]))
    if exe in _DENY_EXE:
        return "sudo is not allowed"
    if allow_protected:
        return None
    script = " ".join(str(part) for part in argv)
    if exe in _SHELLS and any(flag in argv for flag in ("-lc", "-c", "-l")):
        for marker in _PROTECTED_MARKERS:
            if marker in script:
                return "that path is protected"
    if exe in _WRITERS:
        for arg in argv[1:]:
            text = str(arg)
            if text.startswith("-"):
                continue
            if path_is_protected(text):
                return "that path is protected"
    return None


def host_allowed(host_header, port):
    if not host_header:
        return False
    host = str(host_header).strip().lower()
    name, got_port = _split_host(host)
    if got_port and str(got_port) != str(port):
        return False
    return name in _ALLOWED_HOSTS


def origin_allowed(origin):
    if not origin:
        return True
    try:
        parsed = urlparse(str(origin))
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return host in _LOOPBACK_ORIGINS


def content_type_ok(value):
    if not value:
        return False
    media = str(value).split(";", 1)[0].strip().lower()
    return media == "application/json"


def _split_host(host):
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return host, ""
        name = host[: end + 1]
        rest = host[end + 1:]
        if rest.startswith(":"):
            return name, rest[1:]
        return name, ""
    if host.count(":") == 1:
        name, port = host.split(":", 1)
        return name, port
    return host, ""


def login_path():
    if _PATH_CACHE["value"]:
        return _PATH_CACHE["value"]
    try:
        proc = subprocess.run(
            ["/bin/zsh", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            text=True,
            timeout=5,
        )
        found = (proc.stdout or "").strip()
    except Exception:
        found = ""
    found = found or os.environ.get("PATH") or "/usr/bin:/bin"
    parts = [part for part in found.split(":") if part]
    home = os.path.expanduser("~")
    for extra in ("/opt/homebrew/bin", "/usr/local/bin", os.path.join(home, "bin")):
        if extra not in parts and os.path.isdir(extra):
            parts.insert(0, extra)
    _PATH_CACHE["value"] = ":".join(parts)
    return _PATH_CACHE["value"]


def child_env():
    env = {}
    for key in ("HOME", "USER", "TMPDIR"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    env["LANG"] = os.environ.get("LANG") or "C.UTF-8"
    env["PATH"] = login_path()
    return env


def _cap(text):
    text = text or ""
    if len(text) <= MAX_OUTPUT_CHARS:
        return text, False
    return text[:MAX_OUTPUT_CHARS] + "\n" + TRUNC_NOTE, True


def _clamp_timeout(timeout_s):
    try:
        value = float(timeout_s if timeout_s is not None else DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_S
    if value < 1:
        value = 1
    if value > MAX_TIMEOUT_S:
        value = MAX_TIMEOUT_S
    return value


def _drain(pipe, box, ceiling):
    parts = []
    total = 0
    over = False
    try:
        while True:
            chunk = pipe.read(65536)
            if not chunk:
                break
            if total + len(chunk) > ceiling:
                over = True
                break
            parts.append(chunk)
            total += len(chunk)
    except Exception:
        pass
    finally:
        box["text"] = "".join(parts)
        box["over"] = over
        try:
            pipe.close()
        except Exception:
            pass


def run_exec(argv, cwd="", timeout_s=None, extra_env=None, checked=False,
             allow_protected=False):
    """``checked`` means the caller already applied deny_reason to the unwrapped argv."""
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
        return {"error": "argv must be a list of strings", "status": 400}
    reason = "" if checked else deny_reason(argv, allow_protected)
    if reason:
        return {"error": reason, "status": 403}
    work = cwd or os.getcwd()
    if not os.path.isdir(work):
        return {"error": "cwd is not a directory", "status": 400}
    timeout = _clamp_timeout(timeout_s)
    started = time.time()
    try:
        proc = subprocess.Popen(
            argv,
            cwd=work,
            env={**child_env(), **(extra_env or {})},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError:
        name = os.path.basename(argv[0]) or argv[0]
        return {
            "exit_code": 127,
            "stdout": "",
            "stderr": name + ": command not found",
            "timed_out": False,
            "truncated": False,
            "incomplete": False,
            "duration_ms": int((time.time() - started) * 1000),
        }
    out_box = {"text": "", "over": False}
    err_box = {"text": "", "over": False}
    threads = [
        threading.Thread(target=_drain, args=(proc.stdout, out_box, HARD_CEILING)),
        threading.Thread(target=_drain, args=(proc.stderr, err_box, HARD_CEILING)),
    ]
    for thread in threads:
        thread.start()
    timed_out = False
    deadline = time.time() + timeout
    while any(thread.is_alive() for thread in threads):
        if out_box.get("over") or err_box.get("over"):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            break
        if time.time() > deadline:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            break
        time.sleep(0.02)
    for thread in threads:
        thread.join(2)
    try:
        code = proc.wait(timeout=2)
    except Exception:
        code = None
    if out_box.get("over") or err_box.get("over"):
        return {
            "error": "output exceeded 4 MB; run a narrower command",
            "status": 413,
        }
    stdout = out_box.get("text") or ""
    stderr = err_box.get("text") or ""
    return {
        "exit_code": None if timed_out else code,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_chars": len(stdout),
        "stderr_chars": len(stderr),
        "timed_out": timed_out,
        "truncated": False,
        "incomplete": timed_out,
        "duration_ms": int((time.time() - started) * 1000),
    }


def _read_capped(path):
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        return None, size, "file is larger than 5 MiB"
    with open(path, "rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if b"\x00" in data:
        return None, size, "binary"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, size, "binary"
    return text, size, ""


def read_file(path, offset=None, limit=None):
    if not path or not isinstance(path, str):
        return {"error": "path is required", "status": 400}
    if not os.path.isfile(path):
        return {"error": "not a file", "status": 404}
    text, size, problem = _read_capped(path)
    if problem == "binary":
        return {"content": "", "size": size, "sha": "", "truncated": False, "binary": True}
    if problem:
        return {"error": problem, "status": 413}
    lines = text.splitlines(keepends=True)
    start = 0
    end = len(lines)
    if offset:
        try:
            start = max(0, int(offset) - 1)
        except (TypeError, ValueError):
            start = 0
    if limit:
        try:
            end = start + max(0, int(limit))
        except (TypeError, ValueError):
            end = len(lines)
    chosen = "".join(lines[start:end])
    shown_end = min(end, len(lines))
    return {
        "content": chosen,
        "size": size,
        "sha": content_sha(text),
        "truncated": shown_end < len(lines),
        "binary": False,
        "lines_from": start + 1,
        "lines_to": shown_end,
        "lines_total": len(lines),
    }


def backup_dir():
    override = (os.environ.get("SURGICALAI_BACKUP_DIR") or "").strip()
    return override or os.path.join(os.path.expanduser("~"), ".surgicalai", "backups")


def backup_file(path):
    """Owner-only copy of a file about to be replaced. Raises OSError if it cannot be made."""
    folder = backup_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    name = "%s.%s_%s.bak" % (
        os.path.basename(path), time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:12])
    target = os.path.join(folder, name)
    with open(path, "rb") as reader:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
    return target


def write_file(path, content, expected_sha="", allow_protected=False):
    if not path or not isinstance(path, str):
        return {"error": "path is required", "status": 400}
    if not isinstance(content, str):
        return {"error": "content must be text", "status": 400}
    # Write through a symlink, so a linked dotfile stays a link.
    path = os.path.realpath(os.path.expanduser(path))
    secret = path_is_protected(path)
    if secret and not allow_protected:
        return {"error": "that path is protected", "status": 403}
    parent = os.path.dirname(path) or "."
    if not os.path.isdir(parent):
        return {"error": "parent directory does not exist", "status": 400}
    existed = os.path.isfile(path)
    current = ""
    if existed:
        text, _size, problem = _read_capped(path)
        if problem == "binary":
            return {"error": "refusing to overwrite a binary file", "status": 409}
        if problem:
            return {"error": problem, "status": 413}
        current = text or ""
    if expected_sha:
        if content_sha(current) != expected_sha:
            return {
                "conflict": True,
                "current_sha": content_sha(current) if existed else "",
                "status": 409,
            }
    mode = None
    if existed:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if current != content:
            try:
                backup_file(path)
            except OSError:
                return {"error": "nothing was written: a backup could not be made", "status": 500}
    tmp_name = ""
    try:
        candidate = os.path.join(parent, ".sai-write-" + uuid.uuid4().hex)
        # A replacement stays private until the original mode is restored. A new
        # file follows the umask, except in a credential folder.
        fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                     0o600 if existed or secret else 0o666)
        tmp_name = candidate
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            if mode is not None:
                os.fchmod(handle.fileno(), mode)
        os.replace(tmp_name, path)
        tmp_name = ""
    except Exception:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
        return {"error": "write failed", "status": 500}
    return {"ok": True, "sha": content_sha(content), "created": not existed}


def list_dir(path):
    if not path or not isinstance(path, str):
        return {"error": "path is required", "status": 400}
    if not os.path.isdir(path):
        return {"error": "not a directory", "status": 404}
    names = sorted(os.listdir(path))
    truncated = len(names) > MAX_LIST_ENTRIES
    entries = []
    for name in names[:MAX_LIST_ENTRIES]:
        full = os.path.join(path, name)
        try:
            st = os.lstat(full)
            kind = "dir" if os.path.isdir(full) else "file"
            size = int(st.st_size)
        except OSError:
            kind = "file"
            size = 0
        entries.append({"name": name, "type": kind, "size": size})
    return {"entries": entries, "truncated": truncated, "total": len(names)}


# ── Administrator actions ────────────────────────────────────────────────────
# macOS asks for the password itself. This process never sees it.

ADMIN_TIMEOUT_S = 600
# sudo finds system tools first; a user-writable folder must not shadow them.
_ADMIN_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"
_SYSTEM_ROOTS = ("/System", "/bin", "/sbin", "/usr")
_admin_lock = threading.Lock()

# Every value reaches the shell through "quoted form of", never by splicing.
ADMIN_SCRIPT = """on run argv
set cmd to "cd " & quoted form of (item 1 of argv) & " &&"
repeat with i from 2 to count of argv
set cmd to cmd & " " & quoted form of (item i of argv)
end repeat
do shell script cmd & " 2>&1" with prompt "SurgicalAI wants to run a command you approved." with administrator privileges without altering line endings
end run"""

# Arguments: new text, target, expected sha ("" for a new file), new sha, temp folder.
# The text is copied somewhere only root can change before it is checked.
# ">" into the existing file keeps its owner and mode.
ADMIN_WRITE_SCRIPT = """set -e
umask 077
copy=$(/usr/bin/mktemp "$5/sai-admin.XXXXXXXX")
trap '/bin/rm -f "$copy"' EXIT
/bin/cat "$1" > "$copy"
sum() { /usr/bin/shasum -a 256 < "$1" | /usr/bin/cut -c1-64; }
[ "$(sum "$copy")" = "$4" ] || exit 4
[ ! -L "$2" ] || exit 3
if [ -n "$3" ]; then
  [ -f "$2" ] || exit 3
  [ "$(sum "$2")" = "$3" ] || exit 3
else
  [ ! -e "$2" ] || exit 3
  umask 022
fi
/bin/cat "$copy" > "$2"
"""


def _osascript(args, timeout):
    return subprocess.run(
        ["/usr/bin/osascript", "-e", ADMIN_SCRIPT, "--"] + args,
        capture_output=True, text=True, errors="replace", timeout=timeout,
    )


def _as_admin(cwd, argv, timeout):
    """Run argv as root behind the macOS password prompt."""
    if not _admin_lock.acquire(blocking=False):
        return {"error": "another administrator request is waiting for the password", "status": 409}
    started = time.time()
    try:
        proc = _osascript([cwd] + argv, timeout)
    except subprocess.TimeoutExpired:
        return {"error": "timed out; the command may still be running", "status": 504}
    except OSError:
        return {"error": "administrator commands need macOS", "status": 503}
    finally:
        _admin_lock.release()
    out, code = proc.stdout or "", proc.returncode
    if out.endswith("\n"):
        out = out[:-1]  # osascript adds one
    if code:
        # "0:90: execution error: <output> (<code>)"
        text = (proc.stderr or "").strip()
        tail = text.rpartition("(")[2].rstrip(")")
        if tail.lstrip("-").isdigit():
            code = int(tail)
            text = text.rpartition("(")[0].strip()
        if code == -128:
            return {"cancelled": True, "status": 409,
                    "error": "Nothing ran. The password prompt was cancelled."}
        out = text.partition("execution error: ")[2] or text
    if len(out) > HARD_CEILING:
        return {"error": "output exceeded 4 MB; run a narrower command", "status": 413}
    return {
        "exit_code": code, "stdout": out, "stderr": "",
        "stdout_chars": len(out), "stderr_chars": 0,
        "timed_out": False, "truncated": False, "incomplete": False,
        "duration_ms": int((time.time() - started) * 1000),
    }


def admin_exec(argv, cwd="", timeout_s=None):
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
        return {"error": "argv must be a list of strings", "status": 400}
    if os.path.basename(argv[0]) in _DENY_EXE:
        return {"error": "write the command after a single sudo", "status": 400}
    work = cwd or os.path.expanduser("~")
    if not os.path.isdir(work):
        return {"error": "cwd is not a directory", "status": 400}
    exe = argv[0]
    if os.sep not in exe:
        exe = shutil.which(exe, path=_ADMIN_PATH)
        if not exe:
            return {"exit_code": 127, "stdout": "", "stderr": argv[0] + ": command not found",
                    "timed_out": False, "truncated": False, "incomplete": False, "duration_ms": 0}
    try:
        timeout = min(ADMIN_TIMEOUT_S, max(1, int(timeout_s or ADMIN_TIMEOUT_S)))
    except (TypeError, ValueError):
        timeout = ADMIN_TIMEOUT_S
    return _as_admin(work, [exe] + argv[1:], timeout)


def _system_path(path):
    if path == "/usr/local" or path.startswith("/usr/local/"):
        return False
    return any(path == root or path.startswith(root + "/") for root in _SYSTEM_ROOTS)


def admin_write(path, content, expected_sha=""):
    """Write a reviewed file that only root can change."""
    if not path or not isinstance(path, str) or not isinstance(content, str):
        return {"error": "path and content are required", "status": 400}
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        return {"error": "the path must be a real path", "status": 400}
    if _system_path(path):
        return {"error": "macOS protects that folder", "status": 403}
    if not os.path.isdir(os.path.dirname(path)):
        return {"error": "parent directory does not exist", "status": 400}
    with tempfile.TemporaryDirectory(prefix="sai-admin-") as folder:
        source = os.path.join(folder, "new")
        with open(source, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        done = _as_admin("/", [
            "/bin/sh", "-c", ADMIN_WRITE_SCRIPT, "sh",
            source, path, expected_sha or "", content_sha(content), "/private/tmp",
        ], ADMIN_TIMEOUT_S)
    if done.get("error"):
        return done
    if done.get("exit_code") == 3:
        return {"conflict": True, "error": "the file changed on disk", "status": 409}
    if done.get("exit_code") != 0:
        return {"error": "write failed", "status": 500}
    return {"ok": True, "sha": content_sha(content)}


def audit(log_path, record):
    if not log_path:
        return
    try:
        parent = os.path.dirname(log_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        line = json.dumps(record, sort_keys=True)
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        return
