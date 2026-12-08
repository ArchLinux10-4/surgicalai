"""Drop and restore the import chain that binds to database.py, for fixtures that need a fresh DB."""
import sys

_PREFIXES = ("routers", "services", "database")


def _is_chain(name: str) -> bool:
    return name in _PREFIXES or name.startswith(("routers.", "services."))


def snapshot_chain() -> dict:
    return {k: v for k, v in sys.modules.items() if _is_chain(k)}


def drop_chain_keep(*keep: str) -> None:
    for name in list(sys.modules):
        if _is_chain(name) and name not in keep:
            del sys.modules[name]


def restore_chain(saved: dict) -> None:
    for name in [n for n in sys.modules if _is_chain(n)]:
        del sys.modules[name]
    sys.modules.update(saved)
    for name, mod in saved.items():
        parent, _, child = name.rpartition(".")
        if parent and parent in saved:
            setattr(saved[parent], child, mod)
