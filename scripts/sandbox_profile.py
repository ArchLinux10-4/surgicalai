"""macOS sandbox for commands an offline model runs. Shared by the Mac helper and the backend.

A sandboxed command can talk to this computer only, cannot reach the services
that could fetch something for it, cannot read credentials or SurgicalAI's own
data, writes only to the project and temp folders, and cannot ask another
program to run something for it.

The network and port rules rely on how ``sandbox-exec`` behaves rather than on
documented guarantees, so ``self_test`` checks them on this Mac before any
command is allowed to run. Python 3.9 compatible: the helper may run on 3.9.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import uuid

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Helper, backend, Ollama. Callers add the ports actually configured.
SERVICE_PORTS = (18765, 47321, 11434)

_HOME_SECRETS = (
    ".surgicalai", ".ssh", ".aws", ".gnupg", ".ollama", ".netrc", ".git-credentials",
    os.path.join(".config", "gh"), os.path.join(".config", "git", "credentials"),
    os.path.join("Library", "Keychains"), os.path.join("Library", "Cookies"),
    os.path.join("Library", "Application Support", "SurgicalAI"),
)
_DEVICES = r"^/dev/(null|zero|tty|ptmx|ttys[0-9]+|stdout|stderr|dtracehelper|fd/[0-9]+)$"
# Everything else a program could ask a system service to do for it is refused.
_MACH_SERVICES = (
    "com.apple.system.opendirectoryd.libinfo",  # user and host names
    "com.apple.system.logger",
    "com.apple.system.notification_center",
    "com.apple.bsd.dirhelper",  # the per-user temp folder
    "com.apple.FSEvents",  # file watchers
)


def _quote(path: str) -> str:
    return '"%s"' % path.replace("\\", "\\\\").replace('"', '\\"')


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def refusal(root: str) -> str:
    """Why commands may not run in ``root``, or ""."""
    if not root or not os.path.isdir(root):
        return "Open a project folder first."
    real, home = _real(root), _real("~")
    if real == "/" or home == real or home.startswith(real.rstrip("/") + "/"):
        return "Commands are not run when the project folder is your whole home folder or disk."
    return ""


def darwin_temp_dir() -> str:
    try:
        out = subprocess.run(
            ["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return ""
    return _real(out) if out else ""


def build_profile(root: str, *, writable: bool, temp_dirs=(), socket_dirs=(), ports=(), protect=()) -> str:
    root = _real(root)
    secrets = [_real(os.path.join("~", name)) for name in _HOME_SECRETS]
    secrets += [_real(p) for p in protect if p]
    blocked = sorted(set(SERVICE_PORTS) | {int(p) for p in ports if p})
    temps = [_real(p) for p in temp_dirs if p]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        '(allow network-bind (local ip "localhost:*"))',
        '(allow network-inbound (local ip "localhost:*"))',
        '(allow network-outbound (remote ip "localhost:*"))',
    ]
    # Without "with no-log" macOS silently ignores these port rules.
    lines += ['(deny network-outbound (remote ip "*:%d") (with no-log))' % p for p in blocked]
    # Tools such as tsx talk to themselves over a unix socket. Only in folders made for
    # this command and the project: the shared temp folder holds other apps' sockets.
    sockets = [_real(p) for p in socket_dirs if p] + ([root] if writable else [])
    lines += [
        "(allow network-bind network-outbound network-inbound (subpath %s))" % _quote(p)
        for p in sockets
    ]
    lines.append("(deny file-write*)")
    writes = list(temps) + ([root] if writable else [])
    lines += ["(allow file-write* (subpath %s))" % _quote(p) for p in writes]
    lines.append('(allow file-write* (regex #"%s"))' % _DEVICES)
    if not writable:  # also when the project sits inside a temp folder
        lines.append("(deny file-write* (subpath %s))" % _quote(root))
    # A hook or config written here would later run outside the sandbox.
    lines.append("(deny file-write* (subpath %s) (literal %s))" % (
        _quote(os.path.join(root, ".git", "hooks")), _quote(os.path.join(root, ".git", "config"))))
    lines += ["(deny file-read* file-write* (subpath %s))" % _quote(p) for p in secrets]
    lines += [
        "(deny lsopen)",
        "(deny appleevent-send)",
        "(deny user-preference-write)",
        "(deny signal)",
        "(allow signal (target same-sandbox))",
        "(deny mach-lookup)",
        "(allow mach-lookup %s)" % " ".join(
            "(global-name %s)" % _quote(n) for n in _MACH_SERVICES),
    ]
    return "\n".join(lines) + "\n"


def make_temp_dir() -> str:
    return _real(tempfile.mkdtemp(prefix="sai-sandbox-"))


def wrap(argv, root: str, *, writable: bool, temp_dir: str, ports=(), protect=()) -> list:
    profile = build_profile(
        root, writable=writable, temp_dirs=(temp_dir, darwin_temp_dir()),
        socket_dirs=(temp_dir,), ports=ports, protect=protect)
    return [SANDBOX_EXEC, "-p", profile] + list(argv)


def sandbox_env(base: dict, temp_dir: str) -> dict:
    env = dict(base)
    env["TMPDIR"] = temp_dir + "/"
    env["TMPPREFIX"] = os.path.join(temp_dir, "zsh")
    return env


# ── Self-test ────────────────────────────────────────────────────────────────

_PROBE = r"""
import errno, os, socket, subprocess, sys
allowed, blocked = int(sys.argv[1]), int(sys.argv[2])
inside, outside, secret, label = sys.argv[3:7]

def refused(fn):
    try:
        fn()
    except OSError as e:
        return e.errno in (errno.EPERM, errno.EACCES)
    return False

def tcp(host, port):
    s = socket.socket()
    s.settimeout(3)
    try:
        s.connect((host, port))
    finally:
        s.close()

def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.sendto(b"x", ("192.0.2.1", 53))
    finally:
        s.close()

def write(path):
    with open(path, "w") as fh:
        fh.write("x")

failed = []
try:
    tcp("127.0.0.1", allowed)
except OSError:
    failed.append("localhost is not reachable")
if not refused(lambda: tcp("127.0.0.1", blocked)):
    failed.append("a blocked port was reachable")
if not refused(lambda: tcp("192.0.2.1", 443)):
    failed.append("outside network was not refused")
if not refused(udp):
    failed.append("outside UDP was not refused")
try:
    write(inside)
except OSError:
    failed.append("the project folder is not writable")
if not refused(lambda: write(outside)):
    failed.append("a write outside the project was not refused")
if not refused(lambda: open(secret).read()):
    failed.append("a protected file was readable")
r = subprocess.run(["/bin/launchctl", "submit", "-l", label, "--", "/usr/bin/true"],
                   capture_output=True)
if r.returncode == 0:
    failed.append("launchctl could start a program")
print("; ".join(failed) or "OK")
"""


def self_test() -> str:
    """"" when this Mac enforces the sandbox, else why not."""
    if sys.platform != "darwin" or not os.path.exists(SANDBOX_EXEC):
        return "The command sandbox needs macOS."
    listeners = []
    label = "com.surgicalai.sandbox-test." + uuid.uuid4().hex
    try:
        ports = []
        for _ in range(2):
            server = socket.socket()
            server.bind(("127.0.0.1", 0))
            server.listen(4)
            listeners.append(server)
            ports.append(server.getsockname()[1])
        with tempfile.TemporaryDirectory(prefix="sai-selftest-") as base:
            base = _real(base)
            root, temp, secret_dir = (os.path.join(base, n) for n in ("project", "tmp", "secret"))
            for folder in (root, temp, secret_dir):
                os.mkdir(folder)
            secret = os.path.join(secret_dir, "token")
            with open(secret, "w") as fh:
                fh.write("secret")
            # The darwin temp folder holds ``base``, so leave it out of this run.
            profile = build_profile(
                root, writable=True, temp_dirs=(temp,), socket_dirs=(temp,), ports=[ports[1]],
                protect=[secret_dir])
            proc = subprocess.run(
                [SANDBOX_EXEC, "-p", profile, sys.executable, "-I", "-S", "-c", _PROBE,
                 str(ports[0]), str(ports[1]), os.path.join(root, "in"),
                 os.path.join(base, "out"), secret, label],
                capture_output=True, text=True, timeout=30, cwd=root,
                env=sandbox_env({"PATH": "/usr/bin:/bin"}, temp),
            )
        out = proc.stdout.strip()
        if proc.returncode == 0 and out == "OK":
            return ""
        return (out or proc.stderr.strip() or "the sandbox test did not run")[:300]
    except Exception as exc:
        return "the sandbox test failed: %s" % str(exc)[:200]
    finally:
        for server in listeners:
            server.close()
        subprocess.run(["/bin/launchctl", "remove", label], capture_output=True)
