"""Keep a test run away from this Mac's real data and running services.

Both conftest.py files import this before any app module: ``database`` fixes
its paths when it is first imported.
"""
import atexit
import ipaddress
import os
import shutil
import sys
import tempfile

import pytest

REAL_HOME = os.path.realpath(os.path.expanduser("~"))
# A developer's Mac usually has both running, and localhost is otherwise allowed.
BLOCKED_PORTS = {11434: "Ollama", 18765: "the Mac helper"}

TEST_HOME = tempfile.mkdtemp(prefix="sai-test-home-")
atexit.register(shutil.rmtree, TEST_HOME, ignore_errors=True)
os.environ["HOME"] = TEST_HOME
os.environ.pop("SURGICALAI_STATE_DIR", None)
# Empty, not unset: load_dotenv() never overrides a variable that already exists.
os.environ["DATABASE_URL"] = ""

_attempts: list[tuple[str, str]] = []


def _is_local(host) -> bool:
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_unspecified


def _guard_network(event, args):
    if event != "socket.connect":
        return
    address = args[1]
    if not (isinstance(address, tuple) and len(address) >= 2):
        return  # a Unix socket
    host, port = address[0], address[1]
    if not _is_local(host):
        target = "the internet"
    elif port in BLOCKED_PORTS:
        target = BLOCKED_PORTS[port]
    else:
        return
    _attempts.append((target, f"{host}:{port}"))
    # Refused, as if nothing is listening. Product code may swallow this, so
    # the test is also failed below.
    raise ConnectionRefusedError(f"tests must not connect to {target}")


sys.addaudithook(_guard_network)


class Guard:
    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        _attempts.clear()
        outcome = yield
        allowed = {"Ollama"} if item.get_closest_marker("ollama_down") else set()
        reached = sorted({f"{name} ({where})" for name, where in _attempts if name not in allowed})
        if reached and outcome.excinfo is None:
            outcome.force_exception(AssertionError(
                "test tried to reach a real service: " + ", ".join(reached)))

    def pytest_collection_finish(self, session):
        database = sys.modules.get("database")
        db_dir = getattr(database, "DB_DIR", None)
        if db_dir and os.path.realpath(db_dir).startswith(os.path.join(REAL_HOME, "")):
            pytest.exit(f"refusing to run: the database folder is the real one ({db_dir})", returncode=3)


def register(config):
    if not config.pluginmanager.hasplugin("sai-isolation"):
        config.pluginmanager.register(Guard(), "sai-isolation")
