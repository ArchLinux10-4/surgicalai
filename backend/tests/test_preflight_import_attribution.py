"""PR7: preflight judges a file's own imports, knows same-turn files, and asks disk about unstaged ones."""
import json

from services.preflight import collect_issues, run_preflight
from services.project_files import candidates, project_file_oracle

BIG = {"src/api/client.ts": "import { a } from './missing1'\nimport { b } from './missing2'\nexport const c = 1\n"}
HOOK = "import { c } from '../api/client'\nexport function useThing() { return c }\n"
SIDEBAR = "import { useThing } from '../hooks/useThing'\nexport function Sidebar() { return useThing() }\n"


def _unresolved(issues):
    return [i for i in issues if i["check"] == "unresolved_import"]


def test_a_correct_hook_is_not_blamed_for_its_dependency_problems():
    session = dict(BIG)
    issues = collect_issues(HOOK, "src/hooks/useThing.ts", session)
    assert _unresolved(issues) == []  # client.ts's own bad imports are not this file's


def test_same_turn_hook_resolves_and_missing_hook_does_not():
    session = {"src/components/Sidebar.tsx": SIDEBAR, **BIG}
    lacking = _unresolved(collect_issues(SIDEBAR, "src/components/Sidebar.tsx", session))
    assert [i["message"] for i in lacking] == ["Unresolved relative import '../hooks/useThing'"]
    proposed = {"src/hooks/useThing.ts": HOOK}
    assert _unresolved(collect_issues(SIDEBAR, "src/components/Sidebar.tsx", session, proposed=proposed)) == []


def test_unstaged_project_file_is_advisory_unless_disk_says_missing():
    code = "import { x } from '../lib/ansi'\nexport const y = x\n"
    f = "src/components/A.tsx"
    no_folder = _unresolved(collect_issues(code, f, {f: code}))
    assert no_folder and no_folder[0]["severity"] == "error"  # no folder: the session is the whole project
    none_oracle = _unresolved(collect_issues(code, f, {f: code}, project_has_file=lambda a, b: None))
    assert none_oracle[0]["severity"] == "advisory"
    assert _unresolved(collect_issues(code, f, {f: code}, project_has_file=lambda a, b: True)) == []
    missing = _unresolved(collect_issues(code, f, {f: code}, project_has_file=lambda a, b: False))
    assert missing[0]["severity"] == "error"


def test_own_import_equal_to_a_transitive_one_is_not_masked():
    f = "src/a/Own.ts"
    code = "import { q } from './nope'\nexport const z = q\n"
    session = {f: "", "src/a/other.ts": "import { q } from './nope'\n"}
    assert len(_unresolved(collect_issues(code, f, session))) == 1


def test_run_preflight_reports_advisories_separately_and_blocks_only_definite_misses():
    f = "src/components/A.tsx"
    original = "export const y = 1\n"
    edit = json.dumps({"filename": f, "symbol": "y", "old_code": "export const y = 1",
                       "new_code": "import { x } from '../lib/ansi'\nexport const y = x"})
    contents = {f: original}
    soft = run_preflight([edit], [], {}, contents, None, lambda a, b: None)
    assert not soft["failing_keys"] and soft["advisories"] and soft["advisories"][0]["check"] == "unresolved_import"
    hard = run_preflight([edit], [], {}, contents, None, lambda a, b: False)
    assert hard["failing_keys"] and hard["problems"][0]["check"] == "unresolved_import"


def test_candidates_mirror_resolution_and_stay_inside_the_project():
    got = candidates("src/components/A.tsx", "../lib/ansi")
    assert "src/lib/ansi.ts" in got and "src/lib/ansi/index.tsx" in got
    assert candidates("a.ts", "../../escape") == []


def test_oracle_is_none_without_a_folder(monkeypatch):
    monkeypatch.setattr("services.repo_tools.session_repo", lambda sid: None)
    assert project_file_oracle("s") is None
