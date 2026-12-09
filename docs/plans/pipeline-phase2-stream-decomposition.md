# Phase 2: decompose giant pipeline stream generators

**Status:** draft — write-only until Phase 1 (`services/pipeline/` package) is merged and used in real sessions.

**Depends on:** Phase 1 verbatim package split on `main`, golden SSE set under `backend/tests/golden/natural_stream_*.json`, facade patch shim kept.

## Goal

Break up the still-monolithic generators without changing event order or behavior:

- `natural_pipeline.run_natural_pipeline_stream` (~13k lines)
- Smaller follow-ons: `chat_stream.run_chat_stream`, `smart_pipeline.analyze_and_plan_stream`

(`run_smart_pipeline_stream` was removed in 0.1.22 — it was unreachable from chat.)

## Guard rails (replace verbatim AST for touched files)

1. Expand golden SSE scenarios to ~8: plain answer, single edit, new file, plan then execute, QA retry, credit-pause resume, `file_needed` HITL, deadline.
2. Keep public-API, layering, patch-shim, unbound (pyflakes), and import-smoke tests green.
3. Retire the AST-hash verbatim test **only** for files Phase 2 edits; leave it for untouched modules.
4. No production monkeypatch retargeting; keep patching `services.pipeline.*`.

## Suggested sequence

1. Extract the ~29 nested helpers inside `run_natural_pipeline_stream` first (`_prepass_resolve_from_repo`, `_await_user_file`, `_tsc_file_introduced_errors`, `_capture_request`, …). Prefer module-level helpers with explicit args over closures.
2. Introduce a plain run-state object for the ~1,290 locals / 4 `nonlocal`s.
3. Peel phases off the single big `try` one at a time into async generators the parent drives with `async for ... yield ...`: setup/deadlines → prepass/file requests → agent loop → edit streaming/parsing → plan-step execution → QA/corrections → final assembly.
4. Then `run_chat_stream` / `analyze_and_plan_stream`.
5. Only in a dedicated cleanup PR: remove the dead first `_extract_json_from_text` and dead first `CHAT_PERSONA`, with proof they are unreferenced.

## Out of scope

- Behavior changes, prompt edits, tool schema changes, or Mac release bumps.
- Hand-rewrites of Phase 1 generated segments that Phase 2 is not actively decomposing.

## Exit

Each peeled phase lands as its own PR with golden + gate green. Phase 2 is complete when no single generator module exceeds a maintainable size and the expanded golden set covers the eight scenarios above.

## Proven constraints (measured on main before Phase 0 removal)

- Seams inside the single large `try` of `run_natural_pipeline_stream`: streaming loop, edit plan, symbol resolve, QA retry, plus apply and emit tails. Cross-phase coupling is high on outer names (reads / reassigns / produce-then-use).
- Rewriting cross-phase names to a state object alias (e.g. `s.<name>`) is disproven for this codebase: dozens of source-reading tests pin exact literals that would change. Prefer **verbatim moved bodies** with explicit prologue unpack and epilogue pack so `git blame -C -C` and pinned strings keep matching.
- Symbol resolve and QA retry blocks have fewer closure-capture hazards than the stream loop (which has `nonlocal` prose helpers and early returns whose state must write back in `finally`).
- `pipeline_source.py` `is_split()` and `module_map.json` `order` must stay in sync when adding modules; `make_manifests.py` hashes are Python 3.13-specific.
- This work needs many more than three targeted test runs (golden recording alone); use a dedicated build and budget.