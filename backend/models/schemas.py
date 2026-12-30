"""Pydantic schemas for all API requests and responses."""
from pydantic import BaseModel, Field, StrictInt, computed_field, validator
from typing import Literal, Optional, List, Any
from enum import Enum


# ─── Settings ────────────────────────────────────────────────────────────────

class SettingsUpdate(BaseModel):
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    architect_model: Optional[str] = None
    surgeon_model: Optional[str] = None
    temperature_architect: Optional[float] = None
    temperature_surgeon: Optional[float] = None
    confidence_threshold: Optional[int] = None
    auto_backup: Optional[bool] = None
    theme: Optional[str] = None
    font_size: Optional[int] = None
    workspace_path: Optional[str] = None
    ollama_enabled: Optional[bool] = None
    ollama_base_url: Optional[str] = None
    ollama_model: Optional[str] = None
    # Claude-only web research toggle (Ask/Plan mode). See
    # services/claude_web_search.py for the tool this enables.
    web_search_enabled: Optional[bool] = None
    git_agent_tools: Optional[bool] = None
    local_agent_tools: Optional[bool] = None
    qa_enabled: Optional[bool] = None
    qa_auto_fix_rounds: Optional[int] = None
    qa_diff_first: Optional[bool] = None
    # "" means the app default for the model in use. Any other value must be an
    # effort level; the request path clamps it to what that model accepts.
    reasoning_effort: Optional[str] = None
    # Local models only. "" is each model's default (thinking on).
    offline_thinking: Optional[Literal["", "off", "low", "medium", "high", "xhigh"]] = None
    # Context window for local models with a documented ceiling. 0 is the default.
    offline_context_window: Optional[int] = None
    # Required when the new window is above this Mac's comfort cap.
    offline_context_window_confirmed: Optional[bool] = None
    # Patch only models the user edited; null resets one model to its maximum.
    context_budget_updates: dict[str, StrictInt | None] | None = None

    @validator("reasoning_effort")
    def _reasoning_effort(cls, value):
        if value is None:
            return None
        cleaned = str(value).strip().lower()
        if cleaned == "":
            return ""
        from services.model_capabilities import VALID_EFFORTS
        if cleaned not in VALID_EFFORTS:
            raise ValueError(
                "reasoning_effort must be empty or one of: " + ", ".join(VALID_EFFORTS)
            )
        return cleaned


class SettingsResponse(BaseModel):
    openai_api_key_set: bool
    anthropic_api_key_set: bool = False
    architect_model: str
    surgeon_model: str
    temperature_architect: float
    temperature_surgeon: float
    confidence_threshold: int
    auto_backup: bool
    theme: str
    font_size: int
    workspace_path: str
    ollama_enabled: bool = False
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    web_search_enabled: bool = True
    git_agent_tools: bool = True
    local_agent_tools: bool = True
    qa_enabled: bool = True
    qa_auto_fix_rounds: int = 1
    qa_diff_first: bool = True
    reasoning_effort: str = ""
    offline_thinking: str = ""
    offline_context_window: int = 0
    context_budgets: dict[str, int] = Field(default_factory=dict)


class LocalAllowlistUpdate(BaseModel):
    rules: list[str] = []
    is_hosted: bool = False


# ─── Chat ─────────────────────────────────────────────────────────────────────

class ChatMessage(BaseModel):
    role: str  # "user" | "assistant" | "system"
    content: str


class ChatRequest(BaseModel):
    session_id: str
    message: str
    file_path: Optional[str] = None
    file_content: Optional[str] = None
    symbol_context: Optional[str] = None
    model: Optional[str] = None


class ChatSession(BaseModel):
    id: str
    title: str
    file_path: Optional[str]
    model: str
    created_at: str
    updated_at: str
    message_count: int = 0


class NewSessionRequest(BaseModel):
    title: str = "New Chat"
    file_path: Optional[str] = None
    model: Optional[str] = None
    repository_id: Optional[str] = None


# ─── Files ────────────────────────────────────────────────────────────────────

class FileNode(BaseModel):
    name: str
    path: str
    type: str  # "file" | "dir"
    children: Optional[List["FileNode"]] = None
    extension: Optional[str] = None
    size: Optional[int] = None


FileNode.model_rebuild()


class FileContent(BaseModel):
    path: str
    content: str
    language: str
    size: int
    lines: int


class SaveFileRequest(BaseModel):
    path: str
    content: str


# ─── AST / Symbols ───────────────────────────────────────────────────────────

class SymbolType(str, Enum):
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    ARROW_FUNCTION = "arrow_function"
    VARIABLE = "variable"


class SymbolInfo(BaseModel):
    name: str
    symbol_type: SymbolType
    start_line: int
    end_line: int
    parent: Optional[str] = None
    indentation: int = 0
    code: str
    signature: str = ""

    @computed_field
    @property
    def full_path(self) -> str:
        if self.parent:
            return f"{self.parent}.{self.name}"
        return self.name


class SymbolMap(BaseModel):
    file_path: str
    language: str
    symbols: List[SymbolInfo]
    imports: List[str] = []
    total_lines: int = 0


# ─── Surgical ─────────────────────────────────────────────────────────────────

class ChangeType(str, Enum):
    MODIFY = "modify"
    ADD = "add"
    DELETE = "delete"
    REFACTOR = "refactor"


class ChangeTarget(BaseModel):
    symbol_path: str
    change_type: ChangeType
    description: str
    new_logic: str
    dependencies: List[str] = []
    confidence: int = 8
    import_changes: List[str] = []    # per-target imports (threaded from Architect plan)
    context_needs: List[str] = []     # semantic sections: "style_block" | "state_declarations" | etc.
    surgeon_context: List[dict] = []  # v3.10: rich context requests resolved before Surgeon runs
    target_line: Optional[int] = None  # v3.11.1: Architect-provided line number for containment validation

    @validator('context_needs', each_item=True, pre=True)
    def coerce_context_needs(cls, v):
        """Architect sometimes returns {type, name} objects instead of plain strings — flatten them."""
        if isinstance(v, dict):
            return v.get('name') or v.get('type') or str(v)
        return str(v)


class ArchitectPlan(BaseModel):
    summary: str
    targets: List[ChangeTarget]
    new_symbols_needed: List[str] = []
    import_changes: List[str] = []
    risks: List[str] = []


class QAResult(BaseModel):
    verdict: str = "skipped"          # safe | warning | blocked | skipped
    qa_score: Optional[int] = None    # 1-10, None if skipped
    summary: str = ""
    import_issues: List[str] = []
    downstream_risks: List[str] = []
    type_errors: List[str] = []
    logic_errors: List[str] = []      # logic correctness issues found by mental tracing
    plan_deviation: str = ""
    skipped_reason: Optional[str] = None
    risk_verdicts: List[dict] = []     # v3.7.1: per-risk verdicts from QA
    # ── Regression-aware retry loop (trace 414dfaef) ─────────────────────
    # hard_blocked: True when the FINAL gate still shows a real `blocked`
    # verdict with concrete compiler/type errors present after the retry
    # budget is exhausted — distinct from a soft "advisory" (borderline
    # score, no confirmed compile errors). Drives the frontend's
    # "Retry with QA" button and a louder warning, instead of the same
    # small badge used for genuinely borderline edits.
    hard_blocked: bool = False
    # regression_detected: True when at least one auto-correction round
    # made tsc-introduced errors WORSE than the prior round (or than the
    # pre-correction baseline) and was rolled back rather than kept.
    regression_detected: bool = False
    # ── Apply-gate provenance (session 3a6150e9 / Option A) ───────────────
    # block_sources: why this edit is blocked — stamped at exact force-block
    # sites ("tsc", "structural", "plan_incomplete", "plan_noop", "llm").
    # machine_verified: True when any source is tsc/structural/plan_* —
    # those hard-stop Apply; LLM-only may Apply after explicit ack.
    block_sources: List[str] = []
    machine_verified: bool = False


class SurgicalOperation(BaseModel):
    """A single search-and-replace operation. The backend applies these mechanically."""
    find: str       # exact text to locate in the file (character-for-character)
    replace: str    # replacement text


class SurgicalChange(BaseModel):
    id: str
    symbol: SymbolInfo
    original_code: str
    new_code: str
    diff: str
    confidence: int = 8
    description: str
    applied: bool = False

    @validator('confidence', pre=True, always=True)
    def _confidence_present(cls, v):
        # Diff-first cards are shown before a score exists. A missing score
        # must not make Apply fail validation.
        if v is None or v == '':
            return 8
        return v

    @validator('symbol', pre=True)
    def _symbol_present(cls, v):
        # The early diff frame only sends name and full_path. Apply can still
        # land the edit from original_code, so fill the rest instead of 422.
        if not isinstance(v, dict):
            return v
        sym = dict(v)
        sym.setdefault('symbol_type', 'variable')
        sym.setdefault('start_line', 0)
        sym.setdefault('end_line', 0)
        sym.setdefault('code', '')
        if not sym.get('name'):
            sym['name'] = (sym.get('full_path') or 'edit').split('.')[-1] or 'edit'
        return sym
    surgeon_notes: List[str] = []
    qa_result: Optional[QAResult] = None
    # v3.4.0: search-and-replace operations (primary apply path)
    operations: List[SurgicalOperation] = []
    # Legacy fields kept for backward compat (v3.3.x sessions still in DB)
    target_element: Optional[str] = None
    replacement: Optional[str] = None
    insert_mode: bool = False
    insert_anchor: Optional[str] = None


class SurgicalAnalyzeRequest(BaseModel):
    file_path: str
    file_content: str
    request: str
    session_id: Optional[str] = None


class SurgicalAnalyzeResponse(BaseModel):
    session_id: str
    plan: ArchitectPlan
    changes: List[SurgicalChange]
    tokens_used: int = 0


class SurgicalApplyRequest(BaseModel):
    file_path: str
    # Compute only. A download has no save step; folder edits acknowledge
    # their IDs in the same transaction that stores the reviewed chat copy.
    preview_only: bool = False
    change_id: Optional[str] = None
    changes: List[SurgicalChange]
    file_content: Optional[str] = None  # Required when file isn't on server disk (uploaded files)
    # Optional: ties this Apply action back to the debug trace for the session
    # it came from (surgical_debug_{session_id}.jsonl). Without this, the Apply
    # button click is structurally invisible in the trace — see change_apply_*
    # _dlog events in routers/surgical.py.
    session_id: Optional[str] = None


class SurgicalApplyResponse(BaseModel):
    file_path: str
    new_content: str
    applied_count: int
    backup_path: Optional[str] = None
    cloud_mode: bool = False
    modified_content: Optional[str] = None
    # Per-change failure reporting (v3.4): changes that could not be applied
    # are listed here instead of silently no-oping or aborting the batch.
    failed_count: int = 0
    failed_changes: List[dict] = Field(default_factory=list)
    # AI rescue tier (v3.5): failed changes that Claude recovered with a
    # validated exact search/replace against the current file content.
    rescued_count: int = 0
    rescued_changes: List[dict] = Field(default_factory=list)


class SurgicalPreviewRequest(BaseModel):
    file_path: str
    file_content: str
    symbol_path: str
    new_code: str


# ─── Git ──────────────────────────────────────────────────────────────────────

class GitStatus(BaseModel):
    is_repo: bool
    branch: Optional[str] = None
    staged: List[str] = []
    unstaged: List[str] = []
    untracked: List[str] = []


class GitCommitRequest(BaseModel):
    repo_path: str
    message: str
    files: Optional[List[str]] = None  # None = all staged


class GitDiffRequest(BaseModel):
    repo_path: str
    file_path: Optional[str] = None


# ─── Context Pinning ──────────────────────────────────────────────────────────

# ─── Project Memory ───────────────────────────────────────────────────────────

class ProjectMemory(BaseModel):
    id: Optional[str] = None
    session_id: Optional[str] = None
    workspace_path: Optional[str] = None
    content: str
    updated_at: Optional[str] = None

# ─── Prompt Templates ─────────────────────────────────────────────────────────

class PromptTemplate(BaseModel):
    id: str
    name: str
    prompt: str
    mode: str
    created_at: str

class PromptTemplateCreate(BaseModel):
    name: str
    prompt: str
    mode: str = "chat"

# ─── Multi-file Surgical ──────────────────────────────────────────────────────

class MultiFileAnalyzeRequest(BaseModel):
    file_paths: List[str]
    file_contents: dict  # {file_path: content}
    request: str
    session_id: Optional[str] = None

class MultiFileAnalyzeResponse(BaseModel):
    session_id: str
    files_analyzed: int
    changes_by_file: dict  # {file_path: SurgicalAnalyzeResponse}
    overall_summary: str

class MultiFileApplyRequest(BaseModel):
    changes_by_file: dict  # {file_path: [change_id, ...]}
    all_changes: dict  # {file_path: [SurgicalChange, ...]}

# ─── Impact Analysis ─────────────────────────────────────────────────────────

class ImpactResult(BaseModel):
    symbol_path: str
    file_path: str
    impact_type: str  # "calls", "imports", "inherits", "uses"
    description: str

class ImpactAnalysisResponse(BaseModel):
    target_symbol: str
    impacts: List[ImpactResult]
    risk_level: str  # "low", "medium", "high"
    summary: str

# ─── Streaming ────────────────────────────────────────────────────────────────

class StreamChunk(BaseModel):
    type: str  # "token", "done", "error", "progress"
    content: str
    metadata: Optional[dict] = None
