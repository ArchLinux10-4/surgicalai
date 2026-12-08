"""frontend_response: real files when present, index.html otherwise, never cached blindly."""
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.frontend_files import NO_CACHE, frontend_response  # noqa: E402


def _dist(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>index</html>", encoding="utf-8")
    (dist / "surgical-ai-icon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    return dist


def test_root_file_is_served_with_no_cache(tmp_path):
    resp = frontend_response(_dist(tmp_path), "surgical-ai-icon.svg")
    assert Path(resp.path).name == "surgical-ai-icon.svg"
    assert resp.headers["cache-control"] == NO_CACHE["Cache-Control"]


def test_unknown_route_falls_back_to_index_with_no_cache(tmp_path):
    resp = frontend_response(_dist(tmp_path), "settings/models")
    assert Path(resp.path).name == "index.html"
    assert resp.headers["cache-control"] == "no-cache"


def test_empty_path_is_index(tmp_path):
    resp = frontend_response(_dist(tmp_path), "")
    assert Path(resp.path).name == "index.html"
    assert resp.headers["cache-control"] == "no-cache"


def test_parent_path_cannot_leave_dist(tmp_path):
    resp = frontend_response(_dist(tmp_path), "../secret.txt")
    assert Path(resp.path).name == "index.html"
