"""Single place that says which model runs which job."""
import json
import os
from functools import lru_cache

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "model_roles.json")


class UnknownRole(KeyError):
    pass


@lru_cache(maxsize=1)
def _table() -> dict:
    with open(_PATH, encoding="utf-8") as f:
        return dict(json.load(f)["roles"])


def model_for(role: str) -> str:
    table = _table()
    if role not in table:
        raise UnknownRole(role)
    from database import get_setting
    keys = [f"model_role_{role}"] + (["qa_model"] if role == "qa" else [])
    for key in keys:
        try:
            value = (get_setting(key, "") or "").strip()
        except Exception:
            value = ""
        if value:
            return value
    return table[role]
