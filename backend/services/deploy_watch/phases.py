"""Map a platform state onto the same phases the side-menu watcher uses."""

BUILDING = ("BUILDING", "QUEUED", "DEPLOYING", "INITIALIZING")
READY = ("READY", "SUCCESS")
FAILED = ("ERROR", "FAILED", "CRASHED")


def phase_for(state: str) -> str:
    raw = (state or "").upper()
    if raw in READY:
        return "ready"
    if raw in FAILED:
        return "error"
    if raw in BUILDING or not raw:
        return "building"
    return "building"


def fingerprint(lines, fallback: str) -> str:
    text = "\n".join(lines[:8]) if lines else fallback
    out = []
    digit = False
    for ch in text:
        if ch.isdigit():
            if not digit:
                out.append("#")
                digit = True
        else:
            digit = False
            out.append(ch)
    return "".join(out)
