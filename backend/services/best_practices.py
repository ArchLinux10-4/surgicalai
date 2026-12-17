"""Shared engineering guidance for Plan mode and Build paths.

Injected into prompts only — no runtime logic. Kept short so all providers
(Claude, GPT, Grok) see the same rules without duplicating framework-specific
rules already in pipeline._CODE_QUALITY_SECTION.
"""

PLAN_BEST_PRACTICES = (
    "## Best practices\n"
    "Write this section for THIS request, not generic advice. Cover:\n"
    "- Grounding: name only files and symbols that exist in the provided code; "
    "if you have not seen something, say so or ask.\n"
    "- Scope: the smallest plan that solves the request; list what is out of scope.\n"
    "- Conventions: the existing pattern, helper or library to follow, and where it lives.\n"
    "- Verification: success criteria, plus the tests, type check or build that prove it.\n"
    "- Risks: callers and exports that could break, security, and what not to touch.\n"
    "Order steps by dependency. Each step is one file and symbol, ends with a "
    "checkable 'done when', and states any assumption. Ask a clarifying question "
    "instead of guessing.\n"
    "- On revision, reconcile the original request and user answers with the latest correction. "
    "Keep unaffected requirements, constraints and exclusions; replace only what the user "
    "superseded. Do not turn earlier suggestions or assumptions into permission.\n"
    "- For bugs, give the smallest reproduction, expected vs actual behavior, and evidence "
    "linking the cause to the symptom. If unproven, label the hypothesis and require confirmation "
    "before editing. Specify the same check failing before and passing after the fix. "
    "For features, identify a realistic failure or boundary case where relevant and how to "
    "verify both the requested behavior and what must stay unchanged. Never claim unrun checks passed.\n"
    "- Before returning a plan, silently match each active requirement to a step or constraint "
    "and a focused check. Reconcile the prose and JSON checklist: same edits, create actions, "
    "dependency order and observable outcomes. Put essential constraints and done conditions "
    "in the relevant step descriptions. Remove unsupported work; flag unresolved blockers."
)

PLAN_FENCE_SYMBOL_RULES = (
    "Symbol rules for the implementation_plan fence (each step is looked up by "
    "filename + symbol; a step that cannot be found is flagged red):\n"
    "- For new files use action=create and the filename as symbol; no existing anchor required. "
    "For edits, symbol must already exist in that file as a top-level function, class, "
    "component or constant, or as Class.method. Copy it exactly from the provided code.\n"
    "- Code inside a component (handlers, state, hooks, JSX) is not a top-level "
    "symbol. Use the enclosing component as symbol and name the inner part in the description.\n"
    "- Never use a concept or UI region as symbol (e.g. 'aspect ratio helpers'). "
    "Something you are about to add does not exist yet; use the nearest existing "
    "symbol that will contain it.\n"
    "- For edits, in description put one identifier or line that already exists next to the "
    "change in backticks (not a new name). Pick something specific, not a common word.\n"
    "- One step per filename + symbol; a repeat of the same pair is dropped. Merge all "
    "changes inside one symbol into that step as a short list.\n"
)
PLAN_FENCE_SYMBOL_RULES_SHORT = (
    'For new files include "action":"create" and use the filename as symbol. '
    "For edits the symbol must already exist in its file (use the enclosing component "
    "for code inside one), its description must quote one existing identifier in "
    "backticks. Use one step per filename + symbol."
)

BUILD_BEST_PRACTICES = (
    "━━━ ENGINEERING RULES (ALL MODELS) ━━━\n"
    "- Do exactly what the request or plan step says. Every changed line must trace to it: "
    "no refactors, renames, reformatting, or comment changes on code you were not asked to change.\n"
    "- Match the file's conventions and the libraries already used. Reuse existing helpers "
    "before writing new ones. Do not add dependencies.\n"
    "- Keep it simple: no speculative abstractions, options or fallbacks. Handle failures that "
    "can really happen and surface them; never swallow errors.\n"
    "- Fix the root cause. Never hardcode to specific inputs or weaken a test to pass it.\n"
    "- Security: no secrets in code, no injection or unsafe eval, validate untrusted input "
    "at boundaries.\n"
    "- If a step cannot be done as written, say why instead of substituting a different change."
)