---
name: Trustworthy tests and CI
overview: Review every test file, fix tests that can pass while the app is broken, and run all of them on a Mac in CI as a required check before merging.
todos:
  - id: safe-strict
    content: Isolate app data in conftest, tighten pytest config, add test-only plugins, make golden test fail on missing file
    status: in_progress
  - id: mac-ci
    content: Run all backend, root, frontend and desktop tests on macos-15 with a ci-ok job; triage failures
    status: pending
  - id: ruleset
    content: Require PR and ci-ok on main; update AGENTS.md and DEPLOYMENT.md
    status: pending
  - id: review-all
    content: Review every test file in risk order, record verdicts, add check_tests.py, replace weak tests, fix E2E pass criteria
    status: pending
  - id: offline-layers
    content: Shared fake Ollama with recorded replies, bundled Ollama start check in the release smoke test, manual offline live check that never pulls models
    status: pending
  - id: mutation
    content: Mutation-test the high-risk modules and strengthen tests for surviving mutants
    status: pending
  - id: rules-doc
    content: Add Writing tests rules to AGENTS.md
    status: pending
isProject: false
---

# Trustworthy tests and CI for the Mac app

## Goal
A green check should mean the DMG app works as the tests claim. A test that cannot fail when its behavior breaks gets fixed, replaced or removed.

## Findings so far
Confirmed by reading the code:
- `backend/tests/test_qa_code_cap.py` and `test_model_tag_persistence.py` test copies of product code.
- `test_file_level_edit_composition.py` defines one test name twice (lines 213 and 228), so the first never runs.
- `test_natural_stream_golden.py` writes a missing golden file and passes.
- `backend/tests/conftest.py` does not isolate app data. `test_dlog_observability.py` calls `init_db()` on whatever path is active.
- `scripts/e2e-plan-build-stream.mjs` passes on one sighting of live code, even if the build never finishes.
- CI runs on Linux, with 66 of 375 backend files and 10 frontend files. It runs no desktop or root `tests/` files.
- `main` has no protection.
- CI uses Python 3.13. The DMG bundles 3.12.16 (`desktop/python-pin.json`).
- `backend/services/tests/test_pr72.py` reads `pipeline_pr72.py`, which does not exist. `backend/services/test_preview_bundle.py` is a script that pytest does not collect.
- `desktop/test/agentBrowser.electron.mjs` and `browserDevice.electron.mjs` are outside `npm test`.
- `scripts/smoke-mac-app.mjs` has no Ollama or offline check.
- `open-folder-mac.yml` runs only by hand or on two old fix branches.
- `npm test` in `frontend` uses an unquoted `src/**/*.test.ts`. All 89 files are one folder deep today, so a file placed deeper or directly in `src/` would be skipped.
- `refactor_gate.sh` fails when the pass count drops, so removing duplicate tests trips it.
- `usage_meter.py`, `local_exec.py`, `git_cli.py` and the helper write under the home folder, not only the database folder.

Reported by the audit sweep, to be confirmed file by file:
- About 70 backend tests and about 100 asserts in root `tests/` check source text instead of behavior.
- A few tests only parse a file or assert a type.

The sweep read only part of the files closely. Step 4 covers all of them.

## Rules for a good test
- It imports and runs the real code, through its public entry point where practical.
- It checks an outcome: returned value, file contents, database row or emitted event.
- It mocks only the edges: model APIs, network, clock.
- A bug test is shown failing with the bug put back.
- Source-text checks stay only as deliberate code rules (import layering, model call inventory, pipeline manifest), labeled as such.

These follow Google's [test behaviors, not implementations](https://abseil.io/resources/swe-book/html/ch12.html) and [mutation testing on changed code](https://testing.googleblog.com/2021/04/mutation-testing.html).

## Rules for a found bug
A failing test or an audit finding is not yet a bug. Before calling it one:
- Reproduce it on the current `main`, running the real code, not a copy or extracted source.
- Use what the DMG uses: the bundled Python version and local SQLite, with temporary app data.
- Show the failing command, the output and the file and line.
- Check that the app can actually reach that code path. If only the test is wrong, fix the test.
- If it cannot be reproduced, report it as unconfirmed and change no app code.

Test PRs change no app code. A confirmed bug, or a refactor needed for testing, gets its own PR, explained first, and you decide whether to merge it.

## Steps
Each step is its own branch and PR. Only tests related to the change are run locally; CI runs the full set.

### 1. Make test runs safe and strict
- In `conftest.py`, set a temporary `HOME` and `SURGICALAI_STATE_DIR` and an empty `DATABASE_URL` before any app import. Fail the run if `database.DB_DIR` resolves to the real home. Give root `tests/` the same guard.
- `pytest.ini`: `testpaths = tests`, `--strict-markers --strict-config`.
- A guard in `tests/isolation.py` limits tests to localhost and fails any test that reaches a real Ollama (11434) or helper (18765). It needs no plugin, so `verify-open-folder-mac.sh` and `refactor_gate.sh` keep working. Fake servers use random ports.
- Random test order (`pytest-randomly`) moves to step 2, where order-dependent failures can be triaged.
- Golden test fails when a file is missing, unless `UPDATE_GOLDEN=1`.

### 2. Run everything on a Mac in CI
- Replace the file lists in `.github/workflows/backend-offline.yml` with jobs on `macos-15` (Apple Silicon, free for this public repo):
  - backend: all of `backend/tests` and `tests/`, on the Python version in `desktop/python-pin.json`. If the AST manifest test depends on 3.13, run only that test on 3.13.
  - The backend job also installs the frontend `node_modules` (TypeScript tests skip without it) and ripgrep.
  - frontend: `tsc --noEmit`, `npm test` with the glob quoted so Node expands it, and ESLint `rules-of-hooks` only
  - desktop: `npm test`, plus the two `.electron.mjs` harnesses. If they cannot run on a hosted runner, add them to the release script instead.
- Update the `refactor_gate.sh` pass counts in any PR that removes tests.
- Run the open-folder build and smoke check weekly and on demand, not on every PR.
- One final `ci-ok` job with `if: always()` that fails unless every job succeeded. No path filters, so the check [always reports](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).
- Keep actions pinned to commit SHAs.
- Triage first-run failures. A confirmed bug follows the rules for a found bug. Anything deferred is `xfail(strict=True)` with a reason, so it cannot be forgotten.
- Print every skip with its reason. Sandbox, Node and `rg` tests must not skip on the Mac runner.
- If the backend job takes over 15 minutes, split it into shards.

### 3. Block merges
- After `ci-ok` is green on three runs in a row, add a ruleset on `main` requiring a PR and `ci-ok`, with an admin bypass for emergencies.
- Update `AGENTS.md` and `DEPLOYMENT.md`: version bumps go through a PR. This changes the current release habit of pushing to `main`.

### 4. Review every test file
- Record each file in `backend/tests/data/test_review.csv`: path, behavior covered, verdict (keep, fix, replace, delete), proof.
- Add `scripts/check_tests.py` to CI: duplicate test names, tests with no check, and `assert True` style asserts. Intentional "must not raise" tests get an explicit marker.
- Review in this order, one PR per batch:
  1. File edits, saving, undo, write gate
  2. Outside access, sandbox, admin and offline tools
  3. Chat and plan/build pipeline
  4. Root `tests/` (replace `exec` of extracted source with real imports)
  5. Frontend, desktop, remaining backend, including the two test files under `backend/services/` (move into `backend/tests` or delete)
- Replace source-text tests with behavior tests using `backend/tests/loop_harness.py`. Delete only true duplicates, after the replacement is in.
- Hosted-only tests (Vercel, Railway, Postgres) are labeled and left as they are.
- Fix the E2E script so it requires both live code and a finished build.

### 5. Prove the important tests can fail
- Run `mutmut` on `snippet_apply.py`, `symbol_label.py`, `outside_access.py`, the write gate, `repo_apply.py` and `offline_tools.py`, one file at a time, on demand.
- For each surviving change that matters, add or strengthen a test. Where `mutmut` cannot run against a module, break the code by hand and record it.
- Not a merge gate.

### 6. Keep it that way
- Add a short "Writing tests" section to `AGENTS.md` with the rules above.

## Offline mode without downloading large models
CI downloads no models. The macOS runner has [7 GB of memory](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), and the large catalog models require 32 GB.

Three layers:

1. **Every PR, fake Ollama.** Move the separate fake servers in `test_offline_tools.py`, `test_offline_egress.py` and `test_offline_client.py` into one shared fake. Feed it replies recorded from real models, including malformed tool calls, cut-off streams and errors. This tests how the app handles a model, not how good the model is.
2. **Every release, real engine with no model.** In `smoke-mac-app.mjs`, start the Ollama bundled in the DMG on a spare port with an empty models folder and check `/api/version`. In CI, a test asserts the version in `desktop/ollama-pin.json` meets every `min_ollama` in `ollama_models.py`.
3. **Before a release that changes offline code, your Mac.** A new `scripts/offline_live_check.py` runs a few fixed tasks (read a file, propose an edit, run a sandboxed command) against models already installed. It never pulls a model, lists what it skipped, and saves the replies for layer 1.

Layer 3 is manual. A model that is not installed on your Mac stays untested with a real model, and the script says so.

## Done when
- Every test file has a verdict in the review file, and every fix or replacement has proof it can fail.
- All tests run on the Mac runner with no unexplained skips or known failures.
- A deliberately broken PR is blocked from merging.
- Running tests locally leaves `~/.surgicalai` untouched and never contacts a running Ollama or helper.
- The release smoke test starts the bundled Ollama.

## Limits
This cannot prove there are no missed bugs. It shows that the tests on the riskiest code fail when that code breaks, and removes the known ways of passing by accident. Scoring model quality is out of scope; the offline live check only confirms the flow works.