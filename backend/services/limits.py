"""Caps shared by the prompt text and the code that enforces them.

A number in a prompt and a different number in the parser is how a model
gets told five and then handed eight.
"""

MAX_SEARCH_TERMS = 5
SEARCH_HITS_PER_FILE = 8
SEARCH_MAX_HITS = 40
READ_MAX_CHARS = 80_000
GITHUB_READ_MAX_CHARS = 14_000
LOCAL_OUTPUT_MAX_CHARS = 100_000
ASK_PLAN_MAX_CALLS = 8
OFFLINE_OUTPUT_MAX_CHARS = 20_000
MCP_MAX_CHARS = 40_000

# Open-folder tools only. Hosted Postgres never reaches them
# (repo_tools.session_repo returns None).
REPO_SEARCH_MAX_TERMS = 20
REPO_SEARCH_HITS_PER_FILE = 50
REPO_SEARCH_MAX_HITS = 300
REPO_SEARCH_MAX_CHARS = 120_000
REPO_LIST_MAX = 2000
REPO_FIND_MAX = 500
REPO_READ_MAX_CHARS = 120_000
REPO_ALL_FILES_LIMIT = 200_000

# Findings a checker collects when a caller will filter or diff them. The linters report at most 8
# by default, which is right for a prompt. A gate that compares before and after, or that drops
# findings it does not care about (pyflakes unused imports), must see them all first, or a new
# error lands past the cut-off and is never reported.
LINT_SCAN_LIMIT = 200
