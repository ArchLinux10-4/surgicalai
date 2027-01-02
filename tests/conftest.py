"""The same data and service isolation as backend/tests."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "tests"))
import isolation  # noqa: E402


def pytest_configure(config):
    isolation.register(config)
