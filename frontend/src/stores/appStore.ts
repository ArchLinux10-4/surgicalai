import { retainFailedWrite } from '../lib/releaseReview'
import { create } from 'zustand'
import { recordProgress } from '../lib/healProgress'
import type { ChatSession, ChatMessage, FileContent, SurgicalAnalysis, AppSettings, FileNode, PromptTemplate, ImpactAnalysis, GitHubTargetState, ToolActivityEvent, ToolRow } from '../types'
import { applyToolEvent, stopRunning } from '../lib/toolActivity'
import { api } from '../api/client'
import type { EditLiveEvent } from '../api/client'
import { clientLog } from '../lib/clientLog'
import { normalizeQuestions } from '../lib/planQuestions'
import type { PlanQuestion } from '../lib/planQuestions'
import { clearPending, normalizeOrigin, setPending, type PendingMap } from '../lib/pendingQuestions'
import { applyPlanEventToSlice, emptyPlanSlice, type PlanSlice } from '../lib/planSlices'
import { closePlan, openPlan, type PlanTabState } from '../lib/planTabs'
import { isPlanViewActive } from '../lib/planView'
import { parsePastedBlocks, type PastedBlock } from '../lib/pastedBlocks'
import { isBuildUxEnabled } from '../buildux/flag'
import {
  appendBuildCard,
  appendEdit,
  appendTool,
  noteText,
  noteThinking,
  type TimelineSegment,
} from '../lib/streamTimeline'

export type LiveEditMode = 'symbol' | 'lines' | 'snippet' | 'new_file' | 'unresolved'

export interface LiveEditCardState {
  id: string
  kind: 'edit' | 'new_file'
  filename: string
  symbol: string
  mode: LiveEditMode
  original: string | null
  originalTruncated: boolean
  oldCode: string
  newCode: string
  status: 'writing' | 'done' | 'dropped'
  reason?: string
  capped: boolean
  startLine: number | null
  endLine: number | null
}

const LIVE_EDIT_MODES = new Set<LiveEditMode>(['symbol', 'lines', 'snippet', 'new_file', 'unresolved'])

function liveEditMode(value: string | undefined): LiveEditMode {
  return value && LIVE_EDIT_MODES.has(value as LiveEditMode) ? value as LiveEditMode : 'unresolved'
}

// Shared across ChatPanel (model picker) and SettingsModal (models tab) so
// that verifying a new provider key (e.g. Grok) — which happens in
// SettingsModal — is reflected immediately in ChatPanel's picker without a
// page reload. Both previously kept their own independent local
// `useState`/`useEffect(fetch, [])` copies with no way to notify each other.
export interface AvailableModel {
  id: string
  name: string
  role: string
  description?: string
  cost?: number
  provider?: string
  installed?: boolean
  /** Local models only: it has tools, so it can draft and build plans. */
  tools?: boolean
  large?: boolean
  effort_levels?: string[]
  effort_default?: string | null
  effort_vendor_default?: string | null
  context_budget?: { app_minimum: number; model_maximum: number }
}

export interface PreviewBundlePayload {
  entry?: string
  entryImport?: string
  files: Record<string, string>
  dependencies?: Record<string, string>
  unresolved?: string[]
  component?: string
}

interface AppState {
  // Settings
  settings: AppSettings | null
  settingsOpen: boolean
  settingsInitialTab: string | null
  setSettings: (s: AppSettings) => void
  setSettingsOpen: (v: boolean) => void
  setSettingsInitialTab: (tab: string | null) => void
  githubTargets: Record<string, GitHubTargetState | undefined>
  setGithubTarget: (sessionId: string, value: GitHubTargetState | undefined) => void

  // Model picker list — shared so any component that adds/verifies a
  // provider key can call refreshModels() and have every consumer
  // (ChatPanel's inline picker, SettingsModal's Models tab) update in sync.
  availableModels: AvailableModel[]
  setAvailableModels: (m: AvailableModel[]) => void
  refreshModels: () => Promise<void>

  // Active file
  activeFile: FileContent | null
  setActiveFile: (f: FileContent | null) => void
  fileTree: FileNode | null
  setFileTree: (t: FileNode | null) => void

  // Chat
  sessions: ChatSession[]
  activeSessions: string | null
  messages: ChatMessage[]
  isLoading: boolean
  setSessions: (s: ChatSession[]) => void
  setActiveSession: (id: string | null) => void
  setMessages: (m: ChatMessage[]) => void
  addMessage: (m: ChatMessage) => void
  setLoading: (v: boolean) => void

  // Surgical
  surgicalAnalysis: SurgicalAnalysis | null
  setSurgicalAnalysis: (a: SurgicalAnalysis | null) => void
  surgicalPanelOpen: boolean
  setSurgicalPanelOpen: (v: boolean) => void

  // UI
  sidebarTab: 'files' | 'sessions' | 'context' | 'github' | 'linear' | 'vercel' | 'aws' | 'railway'
  setSidebarTab: (t: 'files' | 'sessions' | 'context' | 'github' | 'linear' | 'vercel' | 'aws' | 'railway') => void
  awsTerminalLines: {
    sessionId: string
    command: string
    stdout: string
    stderr: string
    exit_code: number
    level?: string
    title?: string
    target?: string
    files?: { name: string; content: string }[]
  }[]
  pushAwsTerminalLine: (line: {
    sessionId: string
    command: string
    stdout: string
    stderr: string
    exit_code: number
    level?: string
    title?: string
    target?: string
    files?: { name: string; content: string }[]
  }) => void
  // Live SSE reply. Not persisted and not cloned — the closure belongs to the
  // stream that asked for approval.
  awsApproval: {
    sessionId: string
    command: string
    level?: string
    title?: string
    target?: string
    reply: (resp: { action: 'approve' | 'reject' | 'edit'; command?: string }) => boolean
  } | null
  setAwsApproval: (value: AppState['awsApproval']) => void
  gitTerminalLines: {
    sessionId: string
    command: string
    stdout: string
    stderr: string
    exit_code: number
    level?: string
    title?: string
    target?: string
    summary?: string
  }[]
  pushGitTerminalLine: (line: AppState['gitTerminalLines'][number]) => void
  gitApproval: {
    sessionId: string
    command: string
    level?: string
    title?: string
    target?: string
    summary?: string
    reply: (resp: { action: 'approve' | 'reject' | 'edit'; command?: string }) => boolean
  } | null
  setGitApproval: (value: AppState['gitApproval']) => void
  localTerminalLines: {
    sessionId: string
    command: string
    stdout: string
    stderr: string
    exit_code: number
    level?: string
    title?: string
    target?: string
  }[]
  pushLocalTerminalLine: (line: AppState['localTerminalLines'][number]) => void
  // Live SSE reply. Not persisted and not cloned — the closure belongs to the
  // stream that asked for approval.
  localApproval: {
    sessionId: string
    command: string
    level?: string
    title?: string
    target?: string
    summary?: string
    cwd?: string
    allowAlways?: boolean
    action?: string
    allowEdit?: boolean
    reply: (resp: { action: 'approve' | 'reject' | 'edit' | 'skip'; command?: string; always?: boolean }) => boolean
  } | null
  setLocalApproval: (value: AppState['localApproval']) => void
  gitSteps: { sessionId: string; name: string; ok: boolean; detail: string }[]
  pushGitStep: (step: AppState['gitSteps'][number]) => void
  clearGitRun: (sessionId: string) => void
  gitResult: {
    sessionId: string
    action?: string
    ok: boolean
    branch: string
    pr_url: string
    commit: string
    fix_url: string
    next: string
    verified: string[]
  } | null
  setGitResult: (value: AppState['gitResult']) => void
  gitFollowup: string | null
  setGitFollowup: (value: string | null) => void
  mcpApproval: {
    sessionId: string
    server: string
    serverName?: string
    tool: string
    arguments: Record<string, unknown>
    reply: (resp: { action: 'approve' | 'reject' }) => boolean
  } | null
  setMcpApproval: (value: AppState['mcpApproval']) => void
  mcpCalls: {
    sessionId: string
    server: string
    tool: string
    ok: boolean
    error?: string
    text?: string
  }[]
  pushMcpCall: (line: AppState['mcpCalls'][number]) => void
  previewCheck: {
    sessionId: string
    checkId: string
    entry?: string
    bundle: PreviewBundlePayload
    baselineBundle?: PreviewBundlePayload | null
    unresolved?: string[]
    reply: (payload: Record<string, unknown>) => boolean
  } | null
  setPreviewCheck: (value: AppState['previewCheck']) => void
  sidebarPanelOpen: boolean
  setSidebarPanelOpen: (open: boolean) => void
  sidebarPinned: boolean
  setSidebarPinned: (pinned: boolean, opts?: { persist?: boolean }) => void
  imageStudioOpen: boolean
  setImageStudioOpen: (open: boolean) => void
  sendLinearIssue: ((issue: any) => void) | null
  setSendLinearIssue: (fn: ((issue: any) => void) | null) => void
  rightTab: 'editor' | 'diff' | 'git'
  setRightTab: (t: 'editor' | 'diff' | 'git') => void
  workspacePath: string
  setWorkspacePath: (p: string) => void
  repositories: import('../types').Repository[]
  setRepositories: (repos: import('../types').Repository[]) => void
  openFolderOpen: boolean
  setOpenFolderOpen: (open: boolean) => void



  // Project memory
  projectMemory: string
  setProjectMemory: (m: string) => void
  memoryPanelOpen: boolean
  setMemoryPanelOpen: (v: boolean) => void

  // Prompt templates
  templates: PromptTemplate[]
  setTemplates: (t: PromptTemplate[]) => void

  // Streaming
  streamingMessage: string
  setStreamingMessage: (m: string) => void
  isStreaming: boolean
  setIsStreaming: (v: boolean) => void
  streamProgress: string
  setStreamProgress: (p: string) => void

  // Per-session streaming state (concurrent sessions)
  streamingSessions: Record<string, { isStreaming: boolean; streamingMessage: string; streamProgress: string }>
  setSessionStreaming: (sessionId: string, isStreaming: boolean) => void
  setSessionStreamingMessage: (sessionId: string, msg: string) => void
  setSessionStreamProgress: (sessionId: string, progress: string) => void
  clearSessionStream: (sessionId: string) => void
  liveEdits: Record<string, Record<string, LiveEditCardState>>
  liveEditOrder: Record<string, string[]>
  applyLiveEdit: (sessionId: string, ev: EditLiveEvent) => void
  sessionTimeline: Record<string, TimelineSegment[]>
  noteTimelineThinking: (sessionId: string, phase: 'start' | 'delta' | 'end', delta?: string) => void
  noteTimelineText: (sessionId: string, from: number) => void
  appendTimelineBuild: (sessionId: string, id: string) => void
  toolActivity: Record<string, { startedAt: number; rows: ToolRow[] }>
  beginToolActivity: (sessionId: string) => void
  applyToolActivity: (sessionId: string, ev: ToolActivityEvent) => void
  stopToolActivity: (sessionId: string) => void
  qaNotes: Record<string, Record<string, any>>
  qaProgress: Record<string, Record<string, any>>
  qaHeals: Record<string, Record<string, any>>
  setQaHeal: (sessionId: string, changeId: string, heal: any) => void
  setQaNote: (sessionId: string, changeId: string, qa: any) => void
  setQaProgress: (sessionId: string, changeId: string, progress: any) => void
  clearQaProgress: (sessionId: string) => void

  // Multi-file
  multiFileMode: boolean
  setMultiFileMode: (v: boolean) => void
  selectedFiles: string[]
  toggleSelectedFile: (path: string) => void
  clearSelectedFiles: () => void

  // Impact analysis
  impactAnalysis: ImpactAnalysis | null
  setImpactAnalysis: (a: ImpactAnalysis | null) => void

  // Session files (per-chat)
  sessionFiles: import('../types').SessionFile[]
  setSessionFiles: (files: import('../types').SessionFile[]) => void
  addSessionFile: (file: import('../types').SessionFile) => void
  removeSessionFile: (fileId: string) => void
  // Shared file filter — keeps the side panel + chat-box tray + mobile in sync
  fileFilter: import('../lib/fileClassify').FileFilter
  setFileFilter: (f: import('../lib/fileClassify').FileFilter) => void

  // Agentic tasks
  agentTasks: import('../types').AgentTask[]
  taskRunId: string | null
  taskPreamble: string
  setAgentTasks: (tasks: import('../types').AgentTask[]) => void
  updateAgentTask: (id: string, patch: Partial<import('../types').AgentTask>) => void
  clearAgentTasks: () => void
  setTaskRunId: (id: string | null) => void
  setTaskPreamble: (s: string) => void

  // Agent phase (dual-agent mission control)
  agentPhase: 'idle' | 'planning' | 'executing' | 'complete'
  setAgentPhase: (phase: 'idle' | 'planning' | 'executing' | 'complete') => void

  // One plan document per chat. Tabs are keyed by plan id and survive
  // switching chats. Clarifying questions stay global: they belong to the
  // live turn in the chat the user is looking at.
  plansBySession: Record<string, PlanSlice>
  planTabs: PlanTabState
  planMeta: Record<string, { sessionId: string; title: string; orphaned: boolean }>
  /** Open clarifying questions per chat session (a Build question must not show in another chat). */
  pendingQuestions: PendingMap
  clearPendingQuestions: (sessionId: string) => void
  setPlanSlice: (sessionId: string, slice: PlanSlice) => void
  applyPlanEvent: (sessionId: string, event: any) => void
  markPlansOrphaned: (sessionIds: string[]) => void
  rekeyPlanSlice: (oldSessionId: string, newSessionId: string) => void
  openPlanTab: (planId: string, opts?: { activate?: boolean }) => 'opened' | 'activated' | 'full'
  closePlanTab: (planId: string) => void
  showChat: () => void
  planBuildErrorBySession: Record<string, string>
  setPlanBuildError: (sessionId: string, message: string) => void
  clearPlanBuildError: (sessionId: string) => void

  // Pending chat input — set from sidebar components (e.g. deploy watcher)
  pendingChatInput: string | null
  setPendingChatInput: (msg: string | null) => void
  // Deploy Watch → sidebar rail dots (vercel / railway icons).
  deployRail: { vercel?: 'building' | 'error'; railway?: 'building' | 'error' }
  setDeployRail: (
    target: 'vercel' | 'railway',
    phase: 'building' | 'error' | null,
  ) => void
  clearDeployRail: (targets?: Array<'vercel' | 'railway'>) => void
  // Polled deploy activity (useDeployActivity) → rail dot fallback when deployRail has nothing.
  deployActive: { vercel?: boolean; railway?: boolean }
  setDeployActive: (target: 'vercel' | 'railway', active: boolean) => void
  composerAppend: { id: string; text: string } | null
  appendToComposer: (text: string) => void

  // Local in-app browser. The tab fills the main column. Hidden when hosted.
  browserOpen: boolean
  setBrowserOpen: (open: boolean) => void

  // Picked-element chips and browser screenshot pills. Rendered inside the
  // composer card; folded into the outgoing message at send time.
  pickedElements: PickedElementRef[]
  addPickedElement: (el: PickedElementRef) => void
  updatePickedElement: (id: string, patch: Partial<PickedElementRef>) => void
  removePickedElement: (id: string) => void
  clearPickedElements: () => void
  browserShots: BrowserShot[]
  addBrowserShot: (shot: BrowserShot) => void
  removeBrowserShot: (id: string) => void
  clearBrowserShots: () => void

  pastedBySession: Record<string, PastedBlock[]>
  addPastedBlock: (sessionKey: string, block: PastedBlock) => void
  updatePastedBlock: (sessionKey: string, id: string, text: string) => void
  removePastedBlock: (sessionKey: string, id: string) => void
  clearPastedBlocks: (sessionKey: string) => void

  steerQueues: Record<string, SteerQueueItem[]>
  steerPaused: Record<string, boolean>
  enqueueSteer: (sessionId: string, item: SteerQueueItem) => void
  unshiftSteer: (sessionId: string, item: SteerQueueItem) => void
  removeSteer: (sessionId: string, id: string) => void
  moveSteer: (sessionId: string, id: string, dir: -1 | 1) => void
  reorderSteer: (sessionId: string, fromId: string, toId: string) => void
  setSteerPaused: (sessionId: string, paused: boolean) => void
  clearSteerQueue: (sessionId: string) => void
  takeFirstQueued: (sessionId: string) => SteerQueueItem | null
  patchMessage: (id: string, patch: Partial<ChatMessage>) => void
  removeMessage: (id: string) => void
  applySteerFrame: (sessionId: string, frame: { type: string; id?: string; text?: string }) => void
}

export interface SteerQueueItem {
  id: string
  text: string
  pasted: PastedBlock[]
  status: 'queued' | 'sending'
}

export interface BrowserShot {
  id: string
  fileId: string
  filename: string
  thumb: string
  pageUrl: string
}

export interface PickedElementRef {
  id: string
  tag: string
  elId: string | null
  className: string | null
  text: string
  outerHTML: string
  pageUrl: string | null
  cssPath?: string
  xpath?: string
  rect?: { x: number; y: number; width: number; height: number }
  computed?: Record<string, string>
  react?: { component?: string; file?: string; line?: number; owners?: string[] } | null
  screenshot?: string
  screenshotFileId?: string
  source?: { file: string; line: number; score: number; file_id?: string }[]
  styleEdits?: Record<string, string>
  token?: string
}

export const useAppStore = create<AppState>((set, get) => ({
  settings: null,
  settingsOpen: false,
  settingsInitialTab: null,
  setSettings: (settings) => set({ settings }),
  setSettingsOpen: (settingsOpen) => set({ settingsOpen }),
  setSettingsInitialTab: (settingsInitialTab) => set({ settingsInitialTab }),
  githubTargets: {},
  setGithubTarget: (sessionId, value) => set((state) => {
    const githubTargets = { ...state.githubTargets }
    if (value === undefined) delete githubTargets[sessionId]
    else githubTargets[sessionId] = value
    return { githubTargets }
  }),

  availableModels: [],
  setAvailableModels: (availableModels) => set({ availableModels }),
  refreshModels: async () => {
    try {
      const d: any = await api.settings.getModels()
      const models = d?.models || []
      set({ availableModels: models })
      clientLog('models_refreshed', { count: models.length, ids: models.map((m: any) => m.id) })
    } catch (e: any) {
      clientLog('models_refresh_failed', { error: String(e?.message || e).slice(0, 200) })
    }
  },

  activeFile: null,
  setActiveFile: (activeFile) => set((state) => {
    if (!activeFile) return { activeFile: null }
    const sameFile = state.activeFile?.path === activeFile.path
    const viewingPlan = !sameFile && isPlanViewActive({
      browserOpen: state.browserOpen,
      hosted: !!state.settings?.is_hosted,
      planTabs: state.planTabs,
    })
    if (!viewingPlan) return { activeFile }
    return {
      activeFile,
      browserOpen: false,
      planTabs: { ...state.planTabs, activeId: null },
    }
  }),
  fileTree: null,
  setFileTree: (fileTree) => set({ fileTree }),

  sessions: [],
  activeSessions: null,
  messages: [],
  isLoading: false,
  setSessions: (sessions) => set({ sessions }),
  setActiveSession: (activeSessions) => set((state) => {
    const entry = activeSessions ? state.streamingSessions[activeSessions] : null
    return {
      activeSessions,
      ...(activeSessions !== state.activeSessions ? { sessionFiles: [], messages: [] } : {}),
      isStreaming: entry?.isStreaming ?? false,
      streamingMessage: entry?.streamingMessage ?? '',
      streamProgress: entry?.streamProgress ?? '',
    }
  }),
  setMessages: (messages) => set({ messages }),
  addMessage: (m) => set((state) => {
    // Guard: drop messages that belong to a different session (prevents
    // cross-session bleed when the user switches tabs mid-stream)
    if (m.session_id && state.activeSessions && m.session_id !== state.activeSessions) return {}
    const sessions = state.sessions.map((session) =>
      session.id === m.session_id
        ? { ...session, message_count: (session.message_count || 0) + 1 }
        : session,
    )
    return { messages: [...state.messages, m], sessions }
  }),
  setLoading: (isLoading) => set({ isLoading }),

  surgicalAnalysis: null,
  setSurgicalAnalysis: (surgicalAnalysis) => set({ surgicalAnalysis }),
  surgicalPanelOpen: false,
  setSurgicalPanelOpen: (surgicalPanelOpen) => set({ surgicalPanelOpen }),

  sidebarTab: 'sessions',
  awsTerminalLines: [],
  pushAwsTerminalLine: (line) => set((s) => ({
    awsTerminalLines: [...s.awsTerminalLines, line].slice(-40),
  })),
  awsApproval: null,
  setAwsApproval: (awsApproval) => set({ awsApproval }),
  gitTerminalLines: [],
  pushGitTerminalLine: (line) => set((s) => ({
    gitTerminalLines: [...s.gitTerminalLines, line].slice(-40),
  })),
  gitApproval: null,
  setGitApproval: (gitApproval) => set({ gitApproval }),
  localTerminalLines: [],
  pushLocalTerminalLine: (line) => set((s) => ({
    localTerminalLines: [...s.localTerminalLines, line].slice(-40),
  })),
  localApproval: null,
  setLocalApproval: (localApproval) => set({ localApproval }),
  gitSteps: [],
  pushGitStep: (step) => set((s) => ({
    gitSteps: [...s.gitSteps, step].slice(-20),
  })),
  clearGitRun: (sessionId) => set((s) => ({
    gitSteps: s.gitSteps.filter(step => step.sessionId !== sessionId),
    gitResult: s.gitResult?.sessionId === sessionId ? null : s.gitResult,
  })),
  gitResult: null,
  setGitResult: (gitResult) => set(state => retainFailedWrite(state.gitResult, gitResult) ? state : { gitResult }),
  gitFollowup: null,
  setGitFollowup: (gitFollowup) => set({ gitFollowup }),
  mcpApproval: null,
  setMcpApproval: (mcpApproval) => set({ mcpApproval }),
  mcpCalls: [],
  pushMcpCall: (line) => set((s) => ({ mcpCalls: [...s.mcpCalls, line].slice(-12) })),
  previewCheck: null,
  setPreviewCheck: (previewCheck) => set({ previewCheck }),
  setSidebarTab: (sidebarTab) => set({ sidebarTab }),
  sidebarPanelOpen: false,
  setSidebarPanelOpen: (sidebarPanelOpen) => set({ sidebarPanelOpen }),
  sidebarPinned: (() => {
    try {
      const stored = localStorage.getItem('surgicalai_sidebar_pinned')
      return stored ? JSON.parse(stored) : false
    } catch {
      return false
    }
  })(),
  setSidebarPinned: (sidebarPinned, opts) => {
    if (opts?.persist !== false) {
      try {
        localStorage.setItem('surgicalai_sidebar_pinned', JSON.stringify(sidebarPinned))
      } catch {
        // ignore write errors (e.g. private browsing)
      }
    }
    set({ sidebarPinned })
  },
  imageStudioOpen: false,
  setImageStudioOpen: (imageStudioOpen) => set({ imageStudioOpen }),
  sendLinearIssue: null,
  setSendLinearIssue: (fn) => set({ sendLinearIssue: fn }),
  rightTab: 'editor',
  setRightTab: (rightTab) => set({ rightTab }),
  workspacePath: '',
  setWorkspacePath: (workspacePath) => set({ workspacePath }),
  repositories: [],
  setRepositories: (repositories) => set({ repositories }),
  openFolderOpen: false,
  setOpenFolderOpen: (openFolderOpen) => set({ openFolderOpen }),



  projectMemory: '',
  setProjectMemory: (projectMemory) => set({ projectMemory }),
  memoryPanelOpen: false,
  setMemoryPanelOpen: (memoryPanelOpen) => set({ memoryPanelOpen }),

  templates: [],
  setTemplates: (templates) => set({ templates }),

  streamingMessage: '',
  setStreamingMessage: (streamingMessage) => set({ streamingMessage }),
  isStreaming: false,
  setIsStreaming: (isStreaming) => set({ isStreaming }),
  streamProgress: '',
  setStreamProgress: (streamProgress) => set({ streamProgress }),

  // Per-session streaming state — enables concurrent sessions
  streamingSessions: {},
  setSessionStreaming: (sessionId, isStreaming) => set((state) => {
    const entry = state.streamingSessions[sessionId] || { isStreaming: false, streamingMessage: '', streamProgress: '' }
    const streamingSessions = { ...state.streamingSessions, [sessionId]: { ...entry, isStreaming } }
    const display = state.activeSessions === sessionId ? { isStreaming } : {}
    return { streamingSessions, ...display }
  }),
  setSessionStreamingMessage: (sessionId, streamingMessage) => set((state) => {
    const entry = state.streamingSessions[sessionId] || { isStreaming: false, streamingMessage: '', streamProgress: '' }
    const streamingSessions = { ...state.streamingSessions, [sessionId]: { ...entry, streamingMessage } }
    const display = state.activeSessions === sessionId ? { streamingMessage } : {}
    return { streamingSessions, ...display }
  }),
  setSessionStreamProgress: (sessionId, streamProgress) => set((state) => {
    const entry = state.streamingSessions[sessionId] || { isStreaming: false, streamingMessage: '', streamProgress: '' }
    const streamingSessions = { ...state.streamingSessions, [sessionId]: { ...entry, streamProgress } }
    const display = state.activeSessions === sessionId ? { streamProgress } : {}
    return { streamingSessions, ...display }
  }),
  clearSessionStream: (sessionId) => set((state) => {
    const { [sessionId]: _, ...rest } = state.streamingSessions
    const { [sessionId]: _edits, ...liveRest } = state.liveEdits
    const { [sessionId]: _order, ...orderRest } = state.liveEditOrder
    const { [sessionId]: _tools, ...toolRest } = state.toolActivity || {}
    const { [sessionId]: _notes, ...noteRest } = state.qaNotes || {}
    const { [sessionId]: _prog, ...progRest } = state.qaProgress || {}
    const { [sessionId]: _heals, ...healRest } = state.qaHeals || {}
    const { [sessionId]: _timeline, ...timelineRest } = state.sessionTimeline || {}
    const display = state.activeSessions === sessionId
      ? { isStreaming: false, streamingMessage: '', streamProgress: '' }
      : {}
    return { streamingSessions: rest, liveEdits: liveRest, liveEditOrder: orderRest, toolActivity: toolRest, qaNotes: noteRest, qaProgress: progRest, qaHeals: healRest, sessionTimeline: timelineRest, ...display }
  }),

  liveEdits: {},
  liveEditOrder: {},
  sessionTimeline: {},
  noteTimelineThinking: (sessionId, phase, delta = '') => set((state) => {
    if (!sessionId) return state
    const prev = state.sessionTimeline[sessionId] || []
    const next = noteThinking(prev, phase, delta, Date.now())
    if (next === prev) return state
    return { sessionTimeline: { ...state.sessionTimeline, [sessionId]: next } }
  }),
  noteTimelineText: (sessionId, from) => set((state) => {
    if (!sessionId) return state
    const prev = state.sessionTimeline[sessionId] || []
    const next = noteText(prev, from, Date.now())
    if (next === prev) return state
    return { sessionTimeline: { ...state.sessionTimeline, [sessionId]: next } }
  }),
  appendTimelineBuild: (sessionId, id) => set((state) => {
    if (!sessionId || !id) return state
    const prev = state.sessionTimeline[sessionId] || []
    const next = appendBuildCard(prev, id, Date.now())
    if (next === prev) return state
    return { sessionTimeline: { ...state.sessionTimeline, [sessionId]: next } }
  }),
  toolActivity: {},
  qaNotes: {},
  qaProgress: {},
  qaHeals: {},
  beginToolActivity: (sessionId) => set((state) => {
    const { [sessionId]: _old, ...rest } = state.qaNotes || {}
    const { [sessionId]: _prog, ...progRest } = state.qaProgress || {}
    const { [sessionId]: _heals, ...healRest } = state.qaHeals || {}
    return {
      qaNotes: rest,
      qaProgress: progRest,
      qaHeals: healRest,
      toolActivity: {
        ...state.toolActivity,
        [sessionId]: { startedAt: Date.now(), rows: [] },
      },
    }
  }),
  setQaProgress: (sessionId, changeId, progress) => set((state) => ({
    qaProgress: {
      ...state.qaProgress,
      [sessionId]: recordProgress(state.qaProgress[sessionId], changeId, progress, Date.now()),
    },
  })),
  clearQaProgress: (sessionId) => set((state) => {
    const { [sessionId]: _old, ...qaProgress } = state.qaProgress
    return { qaProgress }
  }),
  setQaHeal: (sessionId, changeId, heal) => set((state) => ({
    qaHeals: {
      ...state.qaHeals,
      [sessionId]: { ...(state.qaHeals[sessionId] || {}), [changeId]: heal },
    },
  })),
  setQaNote: (sessionId, changeId, qa) => set((state) => ({
    qaNotes: {
      ...state.qaNotes,
      [sessionId]: { ...(state.qaNotes[sessionId] || {}), [changeId]: qa },
    },
  })),
  applyToolActivity: (sessionId, ev) => set((state) => {
    if (!sessionId || !ev?.id) return state
    const now = Date.now()
    const prev = state.toolActivity[sessionId] || { startedAt: now, rows: [] as ToolRow[] }
    const rows = applyToolEvent(prev.rows, ev, now)
    const timelinePrev = state.sessionTimeline[sessionId] || []
    const timeline = ev.phase === 'start' ? appendTool(timelinePrev, String(ev.id), now) : timelinePrev
    if (rows === prev.rows && timeline === timelinePrev && state.toolActivity[sessionId]) return state
    return {
      toolActivity: {
        ...state.toolActivity,
        [sessionId]: { startedAt: prev.startedAt, rows },
      },
      ...(timeline === timelinePrev ? {} : { sessionTimeline: { ...state.sessionTimeline, [sessionId]: timeline } }),
    }
  }),
  stopToolActivity: (sessionId) => set((state) => {
    const prev = state.toolActivity[sessionId]
    if (!prev) return state
    const rows = stopRunning(prev.rows, Date.now())
    if (rows === prev.rows) return state
    return { toolActivity: { ...state.toolActivity, [sessionId]: { ...prev, rows } } }
  }),
  applyLiveEdit: (sessionId, ev) => set((state) => {
    if (!sessionId || !ev?.id) return state
    const prev = state.liveEdits[sessionId] || {}
    const order = state.liveEditOrder[sessionId] || []
    const existing = prev[ev.id]
    if (ev.op !== 'open' && !existing) return state

    let card: LiveEditCardState
    let nextOrder = order
    if (ev.op === 'open') {
      card = {
        id: ev.id,
        kind: ev.kind === 'new_file' ? 'new_file' : 'edit',
        filename: ev.filename || 'file',
        symbol: ev.symbol || '',
        mode: liveEditMode(ev.mode),
        original: ev.original ?? null,
        originalTruncated: !!ev.original_truncated,
        oldCode: '',
        newCode: '',
        status: 'writing',
        capped: false,
        startLine: ev.start_line ?? null,
        endLine: ev.end_line ?? null,
      }
      if (!order.includes(ev.id)) nextOrder = [...order, ev.id]
    } else {
      card = { ...existing }
      if (ev.symbol) card.symbol = ev.symbol
      if (ev.op === 'delta') {
        const text = ev.text || ''
        if (ev.field === 'old_code') card.oldCode += text
        else card.newCode += text
        if (ev.capped) card.capped = true
      } else if (ev.op === 'close') {
        if (card.status !== 'dropped') card.status = 'done'
        if (ev.mode) card.mode = liveEditMode(ev.mode)
        if ('original' in ev) card.original = ev.original ?? null
        card.originalTruncated = !!ev.original_truncated
        if (ev.filename) card.filename = ev.filename
        if (ev.start_line != null) card.startLine = ev.start_line
        if (ev.end_line != null) card.endLine = ev.end_line
      } else if (ev.op === 'discard') {
        card.status = 'dropped'
        card.reason = ev.reason || 'Dropped'
      }
    }
    const timelinePrev = state.sessionTimeline[sessionId] || []
    const timeline = ev.op === 'open' && !isBuildUxEnabled()
      ? appendEdit(timelinePrev, ev.id, Date.now())
      : timelinePrev
    return {
      liveEdits: { ...state.liveEdits, [sessionId]: { ...prev, [ev.id]: card } },
      liveEditOrder: { ...state.liveEditOrder, [sessionId]: nextOrder },
      ...(timeline === timelinePrev ? {} : { sessionTimeline: { ...state.sessionTimeline, [sessionId]: timeline } }),
    }
  }),

  multiFileMode: false,
  setMultiFileMode: (multiFileMode) => set({ multiFileMode }),
  selectedFiles: [],
  toggleSelectedFile: (path) => set((state) => ({
    selectedFiles: state.selectedFiles.includes(path)
      ? state.selectedFiles.filter(p => p !== path)
      : [...state.selectedFiles, path]
  })),
  clearSelectedFiles: () => set({ selectedFiles: [] }),

  impactAnalysis: null,
  setImpactAnalysis: (impactAnalysis) => set({ impactAnalysis }),

  sessionFiles: [],
  setSessionFiles: (sessionFiles) => set(state => sessionFiles.some(f => f.session_id && f.session_id !== state.activeSessions) ? state : { sessionFiles }),
  addSessionFile: (file) => set((state) => file.session_id && file.session_id !== state.activeSessions ? state : ({ sessionFiles: [...state.sessionFiles.filter(f => f.filename !== file.filename), file] })),
  removeSessionFile: (fileId) => set((state) => ({ sessionFiles: state.sessionFiles.filter(f => f.id !== fileId) })),
  fileFilter: 'all',
  setFileFilter: (fileFilter) => set({ fileFilter }),

  agentTasks: [],
  taskRunId: null,
  taskPreamble: '',
  setAgentTasks: (agentTasks) => set({ agentTasks }),
  updateAgentTask: (id, patch) => set((state) => ({
    agentTasks: state.agentTasks.map(t => t.id === id ? { ...t, ...patch } : t)
  })),
  clearAgentTasks: () => set({ agentTasks: [], taskRunId: null, taskPreamble: '', agentPhase: 'idle' }),
  setTaskRunId: (taskRunId) => set({ taskRunId }),
  setTaskPreamble: (taskPreamble) => set({ taskPreamble }),

  agentPhase: 'idle',
  setAgentPhase: (agentPhase) => set({ agentPhase }),

  plansBySession: {},
  planTabs: { ids: [], activeId: null },
  planMeta: {},
  pendingQuestions: {},
  clearPendingQuestions: (sessionId) => set((s) => ({ pendingQuestions: clearPending(s.pendingQuestions, sessionId) })),
  setPlanSlice: (sessionId, slice) => set((s) => {
    const planMeta = { ...s.planMeta }
    if (slice.planId) {
      planMeta[slice.planId] = {
        sessionId,
        title: slice.title || 'Plan',
        orphaned: slice.orphaned,
      }
    }
    return {
      plansBySession: { ...s.plansBySession, [sessionId]: slice },
      planMeta,
    }
  }),
  applyPlanEvent: (sessionId, event) => {
    if (!sessionId || !event || typeof event !== 'object') return
    if (event.type === 'plan_questions') {
      const questions = normalizeQuestions(event.questions) || []
      set((s) => ({
        pendingQuestions: setPending(s.pendingQuestions, sessionId, {
          questions,
          origin: normalizeOrigin(event.origin),
          runId: typeof event.run_id === 'string' ? event.run_id : undefined,
        }),
      }))
      return
    }
    if (event.type === 'build_paused' && event.reason === 'question') {
      // The pause event carries the id the answer must quote.
      set((s) => {
        const prev = s.pendingQuestions[sessionId]
        if (!prev) return s
        return {
          pendingQuestions: setPending(s.pendingQuestions, sessionId, {
            ...prev,
            decisionId: typeof event.decision_id === 'string' ? event.decision_id : prev.decisionId,
            runId: typeof event.run_id === 'string' ? event.run_id : prev.runId,
          }),
        }
      })
      return
    }
    set((s) => {
      const prev = s.plansBySession[sessionId] || emptyPlanSlice(sessionId)
      const next = applyPlanEventToSlice(prev, event)
      const planMeta = { ...s.planMeta }
      if (next.planId) {
        planMeta[next.planId] = {
          sessionId,
          title: next.title || 'Plan',
          orphaned: next.orphaned,
        }
      }
      let planTabs = s.planTabs
      if (
        (event.type === 'plan_ready' || event.type === 'plan_updated')
        && next.planId
        && s.activeSessions === sessionId
      ) {
        planTabs = openPlan(planTabs, next.planId, { activate: false }).state
      }
      return {
        plansBySession: { ...s.plansBySession, [sessionId]: next },
        planMeta,
        planTabs,
      }
    })
  },
  markPlansOrphaned: (sessionIds) => set((s) => {
    const ids = new Set(sessionIds)
    const plansBySession = { ...s.plansBySession }
    const planMeta = { ...s.planMeta }
    for (const [sid, slice] of Object.entries(plansBySession)) {
      if (!ids.has(sid)) continue
      plansBySession[sid] = { ...slice, orphaned: true }
      if (slice.planId && planMeta[slice.planId]) {
        planMeta[slice.planId] = { ...planMeta[slice.planId], orphaned: true }
      }
    }
    for (const [planId, meta] of Object.entries(planMeta)) {
      if (ids.has(meta.sessionId)) planMeta[planId] = { ...meta, orphaned: true }
    }
    return { plansBySession, planMeta }
  }),
  rekeyPlanSlice: (oldSessionId, newSessionId) => set((s) => {
    const slice = s.plansBySession[oldSessionId]
    if (!slice || !newSessionId || oldSessionId === newSessionId) return {}
    const plansBySession = { ...s.plansBySession }
    delete plansBySession[oldSessionId]
    const next = { ...slice, sessionId: newSessionId, orphaned: false }
    plansBySession[newSessionId] = next
    const planMeta = { ...s.planMeta }
    if (slice.planId) {
      planMeta[slice.planId] = {
        sessionId: newSessionId,
        title: next.title || 'Plan',
        orphaned: false,
      }
    }
    return { plansBySession, planMeta }
  }),
  openPlanTab: (planId, opts) => {
    const opened = openPlan(get().planTabs, planId, opts)
    set({
      planTabs: opened.state,
      browserOpen: opened.result === 'full' ? get().browserOpen : false,
    })
    return opened.result
  },
  closePlanTab: (planId) => set((s) => ({ planTabs: closePlan(s.planTabs, planId) })),
  showChat: () => set((s) => ({
    browserOpen: false,
    planTabs: { ...s.planTabs, activeId: null },
  })),
  planBuildErrorBySession: {},
  setPlanBuildError: (sessionId, message) => set((s) => ({
    planBuildErrorBySession: { ...s.planBuildErrorBySession, [sessionId]: message },
  })),
  clearPlanBuildError: (sessionId) => set((s) => {
    const next = { ...s.planBuildErrorBySession }
    delete next[sessionId]
    return { planBuildErrorBySession: next }
  }),

  pendingChatInput: null,
  setPendingChatInput: (pendingChatInput) => set({ pendingChatInput }),
  deployRail: {},
  setDeployRail: (target, phase) => set((s) => {
    const next = { ...s.deployRail }
    if (phase === null) delete next[target]
    else next[target] = phase
    return { deployRail: next }
  }),
  clearDeployRail: (targets) => set((s) => {
    if (!targets || targets.length === 0) return { deployRail: {} }
    const next = { ...s.deployRail }
    for (const t of targets) delete next[t]
    return { deployRail: next }
  }),
  deployActive: {},
  setDeployActive: (target, active) => set((s) => (
    !!s.deployActive[target] === active
      ? s
      : { deployActive: { ...s.deployActive, [target]: active } }
  )),
  composerAppend: null,
  appendToComposer: (text) => set({ composerAppend: { id: `${Date.now()}-${Math.random()}`, text } }),

  browserOpen: false,
  setBrowserOpen: (browserOpen) => set((s) => (
    browserOpen
      ? { browserOpen: true, planTabs: { ...s.planTabs, activeId: null } }
      : { browserOpen: false }
  )),

  pickedElements: [],
  addPickedElement: (el) => set((s) => (
    s.pickedElements.some(p => p.id === el.id)
      ? s
      : { pickedElements: [...s.pickedElements, el] }
  )),
  updatePickedElement: (id, patch) => set((s) => ({
    pickedElements: s.pickedElements.map((p) => p.id === id ? { ...p, ...patch } : p),
  })),
  removePickedElement: (id) => set((s) => ({ pickedElements: s.pickedElements.filter(p => p.id !== id) })),
  clearPickedElements: () => set({ pickedElements: [] }),
  browserShots: [],
  addBrowserShot: (shot) => set((s) => (
    s.browserShots.some(p => p.id === shot.id)
      ? s
      : { browserShots: [...s.browserShots, shot] }
  )),
  removeBrowserShot: (id) => set((s) => ({ browserShots: s.browserShots.filter(p => p.id !== id) })),
  clearBrowserShots: () => set({ browserShots: [] }),

  pastedBySession: {},
  addPastedBlock: (sessionKey, block) => set((s) => {
    const cur = s.pastedBySession[sessionKey] || []
    return { pastedBySession: { ...s.pastedBySession, [sessionKey]: [...cur, block] } }
  }),
  updatePastedBlock: (sessionKey, id, text) => set((s) => ({
    pastedBySession: {
      ...s.pastedBySession,
      [sessionKey]: (s.pastedBySession[sessionKey] || []).map((b) => b.id === id ? { ...b, text } : b),
    },
  })),
  removePastedBlock: (sessionKey, id) => set((s) => ({
    pastedBySession: {
      ...s.pastedBySession,
      [sessionKey]: (s.pastedBySession[sessionKey] || []).filter((b) => b.id !== id),
    },
  })),
  clearPastedBlocks: (sessionKey) => set((s) => ({
    pastedBySession: { ...s.pastedBySession, [sessionKey]: [] },
  })),

  steerQueues: {},
  steerPaused: {},
  enqueueSteer: (sessionId, item) => set((s) => ({
    steerQueues: { ...s.steerQueues, [sessionId]: [...(s.steerQueues[sessionId] || []), item] },
  })),
  unshiftSteer: (sessionId, item) => set((s) => {
    const cur = (s.steerQueues[sessionId] || []).filter((row) => row.id !== item.id)
    return { steerQueues: { ...s.steerQueues, [sessionId]: [item, ...cur] } }
  }),
  removeSteer: (sessionId, id) => set((s) => ({
    steerQueues: { ...s.steerQueues, [sessionId]: (s.steerQueues[sessionId] || []).filter((row) => row.id !== id) },
  })),
  moveSteer: (sessionId, id, dir) => set((s) => {
    const list = [...(s.steerQueues[sessionId] || [])]
    const index = list.findIndex((row) => row.id === id)
    const next = index + dir
    if (index < 0 || next < 0 || next >= list.length) return s
    const [row] = list.splice(index, 1)
    list.splice(next, 0, row)
    return { steerQueues: { ...s.steerQueues, [sessionId]: list } }
  }),
  reorderSteer: (sessionId, fromId, toId) => set((s) => {
    const list = [...(s.steerQueues[sessionId] || [])]
    const from = list.findIndex((row) => row.id === fromId)
    const to = list.findIndex((row) => row.id === toId)
    if (from < 0 || to < 0 || from === to) return s
    const [row] = list.splice(from, 1)
    list.splice(to, 0, row)
    return { steerQueues: { ...s.steerQueues, [sessionId]: list } }
  }),
  setSteerPaused: (sessionId, paused) => set((s) => ({
    steerPaused: { ...s.steerPaused, [sessionId]: paused },
  })),
  clearSteerQueue: (sessionId) => set((s) => ({
    steerQueues: { ...s.steerQueues, [sessionId]: [] },
    steerPaused: { ...s.steerPaused, [sessionId]: false },
  })),
  takeFirstQueued: (sessionId) => {
    let taken: SteerQueueItem | null = null
    set((s) => {
      if (s.steerPaused[sessionId]) return s
      const list = s.steerQueues[sessionId] || []
      const index = list.findIndex((row) => row.status === 'queued')
      if (index < 0) return s
      taken = list[index]
      return {
        steerQueues: {
          ...s.steerQueues,
          [sessionId]: list.filter((_, i) => i !== index),
        },
      }
    })
    return taken
  },
  patchMessage: (id, patch) => set((s) => ({
    messages: s.messages.map((m) => m.id === id ? { ...m, ...patch } : m),
  })),
  removeMessage: (id) => set((s) => ({
    messages: s.messages.filter((m) => m.id !== id),
  })),
  applySteerFrame: (sessionId, frame) => set((s) => {
    if (frame.type === 'steer_applied' && frame.id) {
      return {
        messages: s.messages.map((m) => m.id === frame.id ? { ...m, _steered: true, _steerStatus: 'applied' as const } : m),
      }
    }
    if (frame.type === 'steer_unapplied' && frame.id) {
      const msg = s.messages.find((m) => m.id === frame.id)
      const parsed = parsePastedBlocks(msg?.content || frame.text || '')
      const item: SteerQueueItem = {
        id: frame.id,
        text: parsed.blocks.length ? parsed.visibleText : (msg?.content || frame.text || ''),
        pasted: parsed.blocks,
        status: 'queued',
      }
      const cur = (s.steerQueues[sessionId] || []).filter((row) => row.id !== item.id)
      return {
        messages: s.messages.filter((m) => m.id !== frame.id),
        steerQueues: { ...s.steerQueues, [sessionId]: [item, ...cur] },
      }
    }
    return s
  }),
}))
