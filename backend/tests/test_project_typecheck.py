"""Local-only compiler integration tests; no application state or network."""

import json
import subprocess

import pytest

from services import project_typecheck as checker


@pytest.fixture
def project(tmp_path):
    try:
        checker._runtime(tmp_path)
    except RuntimeError as exc:
        pytest.skip(str(exc))
    (tmp_path / "tsconfig.json").write_text(json.dumps({
        "compilerOptions": {
            "strict": True, "skipLibCheck": True, "incremental": True,
            "moduleResolution": "node", "types": [],
        },
        "include": ["src"],
    }))
    (tmp_path / "src").mkdir()
    return tmp_path


def test_cross_file_error_in_unchanged_consumer_and_no_writes(project):
    producer = project / "src/value.ts"
    producer.write_text("export const value = 1;")
    (project / "src/main.ts").write_text(
        'import { value } from "./value";\nconst n: number = value;'
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    errors = checker.check_project(str(project), {"src/value.ts": 'export const value = "x";'})
    assert len(errors) == 1
    assert errors[0].startswith("src/main.ts:2:7 TS2322 ")
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_new_files_nested_config_and_real_dependency(project):
    package = project / "src/app"
    dep = package / "node_modules/example"
    dep.mkdir(parents=True)
    (dep / "index.d.ts").write_text("export const value: number | null;")
    (dep / "index.js").write_text("throw Error('must never be executed');")
    (package / "tsconfig.json").write_text(
        '{"extends":"../../tsconfig.json","include":["lib"],'
        '"compilerOptions":{"strictNullChecks":false}}'
    )
    candidates = {
        "src/app/lib/main.ts": 'import { value } from "./new/value"; const n: number = value;',
        "src/app/lib/new/value.ts": 'export { value } from "example";',
    }
    assert checker.check_project(str(project), candidates) == []
    candidates["src/app/lib/unimported.ts"] = 'const n: number = "bad";'
    errors = checker.check_project(str(project), candidates)
    assert len(errors) == 1
    assert errors[0].startswith("src/app/lib/unimported.ts:1:7 TS2322 ")
    assert not (package / "lib").exists()


def test_baseline_shift_duplicate_and_different_site(project):
    line = '{ const n: number = "bad"; }\n'
    (project / "src/main.ts").write_text(line * 2)

    def check(text):
        return checker.check_project(str(project), {"src/main.ts": text})

    assert check("\n" + line * 2) == []
    assert [e.split()[0] for e in check("\n" + line * 3)] == ["src/main.ts:4:9"]
    assert check(line.replace("n:", "other:"))[0].startswith("src/main.ts:1:9 TS2322 ")


def test_missing_dependency_cannot_silently_pass(project):
    text = 'export { value } from "./missing";'
    (project / "src/main.ts").write_text(text)
    with pytest.raises(RuntimeError, match="Unresolved dependency"):
        checker.check_project(str(project), {"src/main.ts": "\n" + text})
    assert checker.check_project(str(project), {"src/missing.ts": "export const value = 1;"}) == []


def test_unverified_inputs(project):
    with pytest.raises(RuntimeError, match="excluded"):
        checker.check_project(str(project), {"outside.ts": "export {};"})
    with pytest.raises(RuntimeError, match="Cannot verify"):
        checker.check_project(str(project), {"src/main.ts": "// @ts-nocheck\nexport {};"})
    (project / "tsconfig.json").unlink()
    with pytest.raises(RuntimeError, match="No tsconfig"):
        checker.check_project(str(project), {"src/main.ts": ""})


def test_no_project_executables(tmp_path, monkeypatch):
    binary = tmp_path / "node_modules/.bin/node"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 1\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent))
    with pytest.raises(RuntimeError, match="Node.js runtime unavailable"):
        checker.check_project(str(tmp_path), {"src/main.ts": ""})


def test_packaged_runtime_does_not_need_node_or_tsc_on_path(project, monkeypatch):
    # Use Node to exercise the same compiler invocation as Electron's Node mode.
    node, compiler = checker._runtime(project)
    monkeypatch.setattr(checker, "_BUNDLED_TS", compiler)
    monkeypatch.setenv("SURGICALAI_COMPILER_ELECTRON", str(node))
    monkeypatch.setenv("PATH", "")
    errors = checker.check_project(str(project), {"src/main.ts": "const x: string = 1"})
    assert len(errors) == 1 and "TS2322" in errors[0]


def test_missing_compiler_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "_APP_TS", tmp_path / "missing.js")
    monkeypatch.setattr(checker.shutil, "which", lambda name, path: "/bin/sh" if name == "node" else None)
    with pytest.raises(RuntimeError, match="compiler unavailable"):
        checker.check_project(str(tmp_path), {"main.ts": ""})

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("node", kwargs["timeout"])

    monkeypatch.setattr(checker, "_runtime", lambda root: ("node", "ts"))
    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        checker.check_project(str(tmp_path), {"main.ts": ""})
