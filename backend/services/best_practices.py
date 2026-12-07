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
    "instead of guessing."
)

PLAN_FENCE_SYMBOL_RULES = (
    "Symbol rules for the implementation_plan fence (each step is looked up by "
    "filename + symbol; a step that cannot be found is flagged red):\n"
    "- symbol must already exist in that file as a top-level function, class, "
    "component or constant, or as Class.method. Copy it exactly from the provided code.\n"
    "- Code inside a component (handlers, state, hooks, JSX) is not a top-level "
    "symbol. Use the enclosing component as symbol and name the inner part in the description.\n"
    "- Never use a concept or UI region as symbol (e.g. 'aspect ratio helpers'). "
    "Something you are about to add does not exist yet; use the nearest existing "
    "symbol that will contain it.\n"
    "- In description, put one identifier or line that already exists next to the "
    "change in backticks (not a new name). Pick something specific, not a common word.\n"
    "- One step per filename + symbol; a repeat of the same pair is dropped. Merge all "
    "changes inside one symbol into that step as a short list.\n"
)
PLAN_FENCE_SYMBOL_RULES_SHORT = (
    "Each step's symbol must already exist in its file (use the enclosing component "
    "for code inside one), its description must quote one existing identifier in "
    "backticks, and there is one step per filename + symbol."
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