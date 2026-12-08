"""services.pipeline.tool_specs: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

from database import get_setting

SURGEON_TOOLS_ANTHROPIC = [
    {
        "name": "edit_code",
        "description": "Replace a specific code region in the target symbol. The old_code must exactly match a substring of the TARGET CODE.",
        "input_schema": {
            "type": "object",
            "properties": {
                "old_code": {
                    "type": "string",
                    "description": "Exact code to find — copy character-for-character from TARGET CODE including whitespace."
                },
                "new_code": {
                    "type": "string",
                    "description": "The replacement code. Use empty string to delete."
                }
            },
            "required": ["old_code", "new_code"]
        }
    },
    {
        "name": "replace_symbol",
        "description": "Replace the entire target symbol with new code. Use for rewrites affecting more than 30 percent of the symbol.",
        "input_schema": {
            "type": "object",
            "properties": {
                "new_code": {
                    "type": "string",
                    "description": "Complete new code for the entire symbol."
                }
            },
            "required": ["new_code"]
        }
    },
    {
        "name": "no_change_needed",
        "description": "The code already implements the requested change correctly. Never use for deletions.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "Brief explanation of why no change is needed."
                }
            },
            "required": ["reason"]
        }
    }
]


SURGEON_TOOLS_OPENAI = [
    {
        "type": "function",
        "function": {
            "name": "edit_code",
            "description": "Replace a specific code region in the target symbol. The old_code must exactly match a substring of the TARGET CODE.",
            "parameters": {
                "type": "object",
                "properties": {
                    "old_code": {
                        "type": "string",
                        "description": "Exact code to find — copy character-for-character from TARGET CODE including whitespace."
                    },
                    "new_code": {
                        "type": "string",
                        "description": "The replacement code. Use empty string to delete."
                    }
                },
                "required": ["old_code", "new_code"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "replace_symbol",
            "description": "Replace the entire target symbol with new code. Use for rewrites affecting more than 30 percent of the symbol.",
            "parameters": {
                "type": "object",
                "properties": {
                    "new_code": {
                        "type": "string",
                        "description": "Complete new code for the entire symbol."
                    }
                },
                "required": ["new_code"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "no_change_needed",
            "description": "The code already implements the requested change correctly. Never use for deletions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Brief explanation of why no change is needed."
                    }
                },
                "required": ["reason"]
            }
        }
    }
]


# ── Phase 2: Agentic Tool-Use Tools (Claude Architect) ──────────────────────
# Used when get_setting('agentic_tool_use') == 'true'.
# Replaces free-text JSON plan + intent=search ReAct with structured tool calls.
# Eliminates JSON fence stripping, _repair_json, brace matching, regex salvage.
AGENTIC_TOOLS_V2 = [
    {
        "name": "search_codebase",
        "description": "Search across all session files for code matching the given terms. Returns matching symbols and code with line numbers. Use to find functions, variables, CSS classes, or any code pattern.",
        "input_schema": {
            "type": "object",
            "properties": {
                "terms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Search terms — function names, variable names, class names, string literals, CSS selectors"
                },
                "reason": {
                    "type": "string",
                    "description": "Brief reason for this search"
                }
            },
            "required": ["terms"]
        }
    },
    {
        "name": "request_file",
        "description": "Request the full content of a specific file from the session, with line numbers. Use when you need to see the complete file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "The filename to retrieve (as shown in the file list)"
                }
            },
            "required": ["filename"]
        }
    },
    {
        "name": "submit_plan",
        "description": "Submit your final plan. Use intent='edit' with targets for code changes, 'chat' for conversation, 'needs_clarification' to ask questions, or 'create' for new files.",
        "input_schema": {
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "enum": ["edit", "chat", "needs_clarification", "create"],
                    "description": "The type of response"
                },
                "targets": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "filename": {"type": "string"},
                            "symbol_path": {"type": "string", "description": "The function/class/component to modify (from the symbol index)"},
                            "change_type": {"type": "string", "enum": ["modify", "add", "delete", "refactor"]},
                            "description": {"type": "string", "description": "What the change does"},
                            "new_logic": {"type": "string", "description": "Detailed description of the new implementation"},
                            "confidence": {"type": "integer", "minimum": 1, "maximum": 10},
                            "import_changes": {"type": "array", "items": {"type": "string"}},
                            "target_line": {"type": "integer", "description": "Line number where the change should be applied"},
                            "context_needs": {"type": "array", "items": {"type": "string"}},
                            "surgeon_context": {"type": "array", "items": {"type": "object"}}
                        },
                        "required": ["filename", "symbol_path", "description", "new_logic"]
                    },
                    "description": "Code changes to make (for edit intent)"
                },
                "chat_response": {"type": "string", "description": "Response text (for chat intent)"},
                "reasoning": {"type": "string", "description": "Your reasoning"},
                "risks": {"type": "array", "items": {"type": "string"}, "description": "Potential risks"},
                "questions": {"type": "array", "items": {"type": "string"}, "description": "Questions (for needs_clarification)"},
                "clarification_response": {"type": "string", "description": "Full clarification response"},
                "summary": {"type": "string"},
                "new_files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "filename": {"type": "string"},
                            "description": {"type": "string"},
                            "dependencies": {"type": "array", "items": {"type": "string"}}
                        }
                    },
                    "description": "New files to create (for create intent)"
                }
            },
            "required": ["intent"]
        }
    }
]


# Extend AGENTIC_TOOLS_V2 with find_callers/find_usages/get_lines, mirroring
# context_resolver's callers/usages/lines request types already proven in the
# Surgeon. Import failure degrades gracefully — base 3 tools still work.
try:
    from services.architect_search_tools import ARCHITECT_SEARCH_TOOLS_V2 as _ARCH_SEARCH_TOOLS_EXT
except Exception:
    _ARCH_SEARCH_TOOLS_EXT = []


AGENTIC_TOOLS_V2 = AGENTIC_TOOLS_V2 + _ARCH_SEARCH_TOOLS_EXT


# Extend AGENTIC_TOOLS_V2 with GitHub App read-side context tools
# (list_prs/get_pr_diff/get_pr_comments/list_issues/get_issue_comments/diff_branches).
# Gated by its OWN flag on top of the existing agentic_tool_use flag — both
# must be "true" before these tools are even added to the tool list, so this
# has zero effect until BOTH flags are explicitly turned on.
try:
    from services.github_context_tools import GITHUB_CONTEXT_TOOLS_V2 as _GH_CTX_TOOLS_EXT
except Exception:
    _GH_CTX_TOOLS_EXT = []


_github_context_tools_flag = get_setting("github_context_tools_enabled", "false").lower() == "true"


if _github_context_tools_flag:
    AGENTIC_TOOLS_V2 = AGENTIC_TOOLS_V2 + _GH_CTX_TOOLS_EXT


# ── P12: Add push_session_file + check_deploy to agentic tools ──
# push_session_file pushes an already-edited session file back to GitHub
# (content from DB, not from the model). check_deploy checks Vercel/Railway
# deployment status. Both are always available when agentic mode is on.
_P12_TOOLS = [
    {
        "name": "push_session_file",
        "description": "Push an already-edited session file back to its GitHub repo. The server reads the applied content from the database — you only provide the filename and commit message. Use ONLY after edits have been applied by the user.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "The session file's basename (e.g. 'LandingPage.tsx')"},
                "message": {"type": "string", "description": "Git commit message"},
                "branch": {"type": "string", "description": "Target branch (defaults to the branch it was loaded from)"},
            },
            "required": ["filename", "message"],
        },
    },
    {
        "name": "check_deploy",
        "description": "Check the latest deployment status from Vercel, Railway, or both. Use when the user asks about deploy status, build failures, or 'did it deploy?'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "provider": {
                    "type": "string",
                    "enum": ["vercel", "railway", "both"],
                    "description": "Which platform to check (defaults to 'both')",
                },
            },
        },
    },
]


AGENTIC_TOOLS_V2 = AGENTIC_TOOLS_V2 + _P12_TOOLS


# ── P13: create_spreadsheet — let Claude generate CSV/Excel files ──
# Uses existing DataLab infrastructure (writer.py + persist.py) to create
# a downloadable file that appears in the session file drawer.
_P13_TOOLS = [
    {
        "name": "create_spreadsheet",
        "description": (
            "Create a CSV or Excel file and add it to the session for the user to download. "
            "Use when the user asks you to generate, export, or create a spreadsheet, CSV, or Excel file. "
            "The file will appear in the session's file list and be downloadable."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Output filename (e.g. 'report.csv' or 'analysis.xlsx'). Extension determines format: .csv → CSV, .xlsx → Excel.",
                },
                "columns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Column headers (e.g. ['Name', 'Price', 'Quantity'])",
                },
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "description": "Data rows — each row is an array of string values matching the columns.",
                },
                "sheet_name": {
                    "type": "string",
                    "description": "Sheet name for Excel files (default: 'Sheet1'). Ignored for CSV.",
                },
            },
            "required": ["filename", "columns", "rows"],
        },
    },
]


AGENTIC_TOOLS_V2 = AGENTIC_TOOLS_V2 + _P13_TOOLS


# Phase 4: Correction handler tool definitions (tool_use migration)
CORRECTION_TOOLS = [
    {
        "name": "submit_fix",
        "description": "Submit a corrected version of a symbol to fix QA issues. new_code must be the COMPLETE replacement for the entire symbol — all imports, all functions, nothing omitted.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol_path": {
                    "type": "string",
                    "description": "Full path or name of the symbol to fix (e.g., 'MyComponent', 'calculatePrice')"
                },
                "new_code": {
                    "type": "string",
                    "description": "Complete corrected code for the entire symbol"
                },
                "description": {
                    "type": "string",
                    "description": "What was fixed in this correction"
                },
                "confidence": {
                    "type": "integer",
                    "description": "Confidence score 1-10 that this fix is correct"
                }
            },
            "required": ["symbol_path", "new_code"]
        }
    },
    {
        "name": "request_symbol_code",
        "description": "Request the current code of a symbol to see its state before fixing.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol_path": {
                    "type": "string",
                    "description": "Name or full path of the symbol to inspect"
                }
            },
            "required": ["symbol_path"]
        }
    },
    {
        "name": "done_fixing",
        "description": "Signal that all QA fixes are complete.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Summary of what was fixed"
                }
            },
            "required": ["summary"]
        }
    }
]


# ── Generic Anthropic→OpenAI tool format converter ─────────────────────────
# Converts {"name": ..., "input_schema": ...} → {"type": "function", "function": {"name": ..., "parameters": ...}}
# Used to give GPT models the same structured tool calls as Claude.
def _anthropic_to_openai_tools(tools: list) -> list:
    """Convert a list of Anthropic-format tools to OpenAI function-calling format."""
    oai_tools = []
    for t in tools:
        oai_tools.append({
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            }
        })
    return oai_tools


# Pre-built OpenAI versions of agentic + correction tools
AGENTIC_TOOLS_V2_OPENAI = _anthropic_to_openai_tools(AGENTIC_TOOLS_V2)


CORRECTION_TOOLS_OPENAI = _anthropic_to_openai_tools(CORRECTION_TOOLS)
