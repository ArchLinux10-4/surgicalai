import type { ChangeSnapshot, ReviewFile } from '../lib/changeSet'
import type { StreamChunk, ProjectMemory, PromptTemplate, ImpactAnalysis, MultiFileAnalysis, MemoryPreset, ToolActivityEvent } from '../types'
import { hydrateToolRows } from '../lib/toolActivity'
import { receiptFor } from '../lib/releaseReview'
import { dispatchStreamChunk, type StreamHandlers } from './streamDispatch'
import type { StreamEvent } from './streamEvents'
import { tapStreamStart } from '../buildux/streamTap.ts'
import { saveBlob } from '../lib/saveBlob'
import { readRewrite } from './promptRewrite'
import { turnGuard } from './turnGuard'

const BASE = (import.meta.env.VITE_API_URL ?? '') + '/api'

/** API base (`{VITE_API_URL||''}/api`) — exported so ancillary helpers
 *  (e.g. clientLog) hit the same origin/prefix as every other API call. */
export const API_BASE = BASE

export type SmartStreamHandlers = {
  onThinking?: (text: string, phase: 'start' | 'delta' | 'end') => void
  onCompacting?: (phase: 'start' | 'done', info?: { summary?: string; compacted_count?: number }) => void
  onEditStart?: () => void
  onEditEnd?: () => void
  onTask?: (event: any) => void
  onFileNeeded?: (
    info: { filename: string; message: string; retry?: boolean },
    respond: (resp: { filename?: string; content?: string; action?: 'skip' }) => boolean,
  ) => void
  onFileCleared?: (filename: string) => void
  onWebSearch?: (event:
    | { phase: 'start' }
    | { phase: 'query'; query: string }
    | { phase: 'results'; results: Array<{ url: string; title: string; domain: string; page_age?: string | null }>; error?: string | null }
  ) => void
  onDoneSources?: (sources: Array<{ url: string; title: string; domain: string; page_age?: string | null }>) => void
  onCreditPaused?: (info: {
    pause_id?: string
    session_id?: string
    remaining_count?: number
    remaining_symbols?: Array<{ filename?: string; symbol?: string }>
    completed_edit_count?: number
    held_write_count?: number
    message?: string
  }) => void
  onPlan?: (event: any) => void
  onAwsCli?: (event: {
    command?: string
    stdout?: string
    stderr?: string
    exit_code?: number
    level?: string
    title?: string
    target?: string
    files?: { name: string; content: string }[]
  }) => void
  onAwsApproval?: (
    command: string,
    reply: (resp: { action: 'approve' | 'reject' | 'edit'; command?: string }) => boolean,
    meta?: { level?: string; title?: string; target?: string },
  ) => void
  onPreviewCheck?: (event: {
    check_id: string
    session_id?: string
    entry?: string
    bundle: Record<string, unknown>
    baseline_bundle?: Record<string, unknown> | null
    unresolved?: string[]
  }, reply: (payload: Record<string, unknown>) => boolean) => void
  onEditLive?: (ev: EditLiveEvent) => void
  onMcpApproval?: (
    info: { server: string; server_name?: string; tool: string; arguments?: Record<string, unknown> },
    reply: (resp: { action: 'approve' | 'reject' }) => boolean,
  ) => void
  onMcpCall?: (event: { server?: string; tool?: string; ok?: boolean; error?: string; text?: string }) => void
  onSteer?: (event: { type: string; id?: string; text?: string }) => void
  onGitCli?: (event: {
    command?: string
    stdout?: string
    stderr?: string
    exit_code?: number
    level?: string
    title?: string
    target?: string
    summary?: string
  }) => void
  onGitApproval?: (
    command: string,
    reply: (resp: { action: 'approve' | 'reject' | 'edit'; command?: string }) => boolean,
    meta?: { level?: string; title?: string; target?: string; summary?: string },
  ) => void
  onGitStep?: (event: { name?: string; ok?: boolean; detail?: string }) => void
  onGitResult?: (event: {
    action?: string
    ok?: boolean
    branch?: string
    pr_url?: string
    commit?: string
    fix_url?: string
    next?: string
    steps?: { name?: string; ok?: boolean; detail?: string }[]
    verified?: string[]
  }) => void
  onToolActivity?: (ev: ToolActivityEvent) => void
  onLocalCli?: (event: {
    command?: string
    stdout?: string
    stderr?: string
    exit_code?: number
    level?: string
    title?: string
    target?: string
  }) => void
  onLocalApproval?: (
    command: string,
    reply: (resp: { action: 'approve' | 'reject' | 'edit' | 'skip'; command?: string; always?: boolean }) => boolean,
    meta?: { level?: string; title?: string; target?: string; summary?: string; action?: string; path?: string; cwd?: string; allowAlways?: boolean; allowEdit?: boolean },
  ) => void
  onPhase?: (phase: string) => void
  onQaNote?: (note: any) => void
  onQaProgress?: (event: any) => void
  onQaDone?: (event: any) => void
  onSessionFilesRefresh?: () => void
}

export type EditLiveEvent = {
  type: 'edit_live'
  op: 'open' | 'delta' | 'close' | 'discard'
  id: string
  kind?: 'edit' | 'new_file'
  filename?: string
  symbol?: string
  mode?: 'symbol' | 'lines' | 'snippet' | 'new_file' | 'unresolved'
  start_line?: number | null
  end_line?: number | null
  original?: string | null
  original_truncated?: boolean
  field?: 'new_code' | 'old_code' | 'content'
  text?: string
  reason?: string
  capped?: boolean
  step?: number
}

/** Fire-and-forget clientLog bridge for wrappers defined in this file.
 *  lib/clientLog.ts imports API_BASE/getAuthToken from here, so clientLog must
 *  be pulled in lazily (dynamic import) to avoid a circular module dependency.
 *  Never throws, never blocks the caller. */
function _log(event: string, data: Record<string, unknown> = {}): void {
  try {
    void import('../lib/clientLog')
      .then((m) => m.clientLog(event, data))
      .catch(() => { /* silent no-op */ })
  } catch {
    /* never throw from a logging call */
  }
}

/** Read JWT from persisted auth store without importing zustand (avoids circular deps).
 *  Auth is stored under `surgicalai-auth-{username}` (namespaced) or legacy `surgicalai-auth`.
 *  Exported so ancillary helpers authenticate exactly like the main client. */
export function getAuthToken(): string | null {
  try {
    // Search for namespaced key first (surgicalai-auth-{username})
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key && key.startsWith('surgicalai-auth-') && key !== 'surgicalai-auth') {
        const data = JSON.parse(localStorage.getItem(key) || '')
        if (data?.token) return data.token
      }
    }
    // Fallback: legacy Zustand persist key
    const raw = localStorage.getItem('surgicalai-auth')
    if (!raw) return null
    const parsed = JSON.parse(raw)
    return parsed?.state?.token ?? parsed?.token ?? null
  } catch {
    return null
  }
}

function authHeaders(): Record<string, string> {
  const token = getAuthToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

/** Build the ws://|wss:// URL for a streaming endpoint.
 *  Mirrors BASE (`{VITE_API_URL||origin}/api`) but swaps the scheme and
 *  carries the JWT as `?token=` because browsers cannot attach Authorization
 *  headers to a WebSocket handshake (and the HTTP auth middleware does not run
 *  for WS scopes — the backend re-auths from this same query param). */
export function wsUrl(path: string): string {
  const apiRoot = (import.meta.env.VITE_API_URL ?? '') || window.location.origin
  const wsRoot = apiRoot.replace(/^http/i, 'ws') // http→ws, https→wss
  const token = getAuthToken() ?? ''
  return `${wsRoot}/api${path}?token=${encodeURIComponent(token)}`
}

/**
 * Stream a request over WebSocket, feeding each `data: ` line to `processLine`
 * exactly as the SSE path does (identical framing — the backend forwards the
 * same StreamingResponse chunks verbatim).
 *
 * WHY WS: Railway caps HTTP requests at 15 min and closes idle ones; WS is
 * exempt from both limits, so long agent runs no longer hit a transport wall.
 *
 * SAFETY — fall back to HTTP (`onOpenFail`) ONLY when the socket never opens.
 * Once the socket is open the server may have already started work; re-running
 * over HTTP would double-apply edits.  A mid-stream drop therefore does NOT
 * fall back — it just ends the stream, and the backend safety-net persists any
 * partial work.  Abort (session switch) mirrors the fetch path: no onDone.
 */
export interface SteerStream extends AbortController {
  sendSteer: (id: string, text: string) => boolean
  isSteerLive: () => boolean
}

const STEER_LIVE_LIMIT = 4000

function attachSteer(controller: AbortController, getSend: () => ((msg: unknown) => void) | null): SteerStream {
  const steer = controller as SteerStream
  let live = false
  steer.sendSteer = (id, text) => {
    const send = getSend()
    if (!live || !send || !text.trim() || text.length > STEER_LIVE_LIMIT) return false
    send({ type: 'steer', id, text })
    return true
  }
  steer.isSteerLive = () => live && !!getSend()
  ;(steer as SteerStream & { _setSteerLive?: (v: boolean) => void })._setSteerLive = (v: boolean) => { live = v }
  return steer
}

function setSteerLive(controller: SteerStream, live: boolean) {
  const flag = (controller as SteerStream & { _setSteerLive?: (v: boolean) => void })._setSteerLive
  flag?.(live)
}

function streamViaWS(
  path: string,
  data: unknown,
  controller: AbortController,
  processLine: (line: string) => void,
  fireDone: () => void,
  onOpenFail: () => void,
  registerSender?: (send: ((msg: unknown) => void) | null) => void,
): void {
  let ws: WebSocket
  try {
    ws = new WebSocket(wsUrl(path))
  } catch {
    onOpenFail()
    return
  }
  let opened = false
  let aborted = false
  let buffer = ''

  const closeWs = () => { aborted = true; try { ws.close() } catch { /* noop */ } }
  controller.signal.addEventListener('abort', closeWs)

  ws.onopen = () => {
    if (controller.signal.aborted) return
    opened = true
    ws.send(JSON.stringify(data))
    // Expose a back-channel sender (human-in-the-loop file responses). Only
    // the WS transport is bidirectional, so this is the sole path that can
    // answer a `file_needed` prompt.
    registerSender?.((msg: unknown) => {
      try { if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg)) } catch { /* noop */ }
    })
  }

  ws.onmessage = (ev: MessageEvent) => {
    if (controller.signal.aborted) return
    buffer += typeof ev.data === 'string' ? ev.data : ''
    const parts = buffer.split('\n')
    buffer = parts.pop() ?? ''
    for (const line of parts) processLine(line.trimEnd())
  }

  // onerror always precedes onclose; do all decisions in onclose (fires once).
  ws.onerror = () => { /* handled in onclose */ }

  ws.onclose = () => {
    controller.signal.removeEventListener('abort', closeWs)
    registerSender?.(null)                  // back-channel is gone
    if (aborted) return                     // user cancelled → match fetch: no onDone
    if (!opened) { onOpenFail(); return }   // never connected → safe to fall back
    if (buffer.trim()) processLine(buffer.trimEnd())
    fireDone()                              // idempotent — no-op if `done` already fired
  }
}

/** Error that carries the HTTP status through to callers.
 *
 *  `request()` used to throw a bare `Error(detail)`, so the status code was
 *  destroyed at the throw site. Callers written as `e?.response?.status` were
 *  therefore ALWAYS reading `undefined`, which is why a burst of uploads that
 *  the server rejected with 429 could not be distinguished from any other
 *  failure — and so could never be retried. */
export class ApiError extends Error {
  status: number
  /** Seconds the server asked us to wait (429 responses carry both a
   *  `Retry-After` header and a `retry_after` body field — see
   *  backend/middleware/rate_limiter.py). */
  retryAfter?: number
  constructor(message: string, status: number, retryAfter?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.retryAfter = retryAfter
  }
}

/** Guard against building a URL from an empty file id.
 *
 *  `/chat/{sid}/files/${fileId}` with an empty id collapses to
 *  `/chat/{sid}/files/`, which the server used to answer with a 307 redirect
 *  to the *list* route. The caller then received a JSON array where it
 *  expected a file, and the apply silently did nothing (proven in session
 *  d021ff07). Fail fast and loudly instead. */
function requireFileId(fileId: string, op: string): string {
  if (!fileId) {
    throw new ApiError(
      `Cannot ${op}: this file has no session id yet. Re-upload the file and try again.`,
      400,
    )
  }
  return fileId
}

function errorText(detail: unknown, status: number): string {
  if (typeof detail === 'string' && detail.trim()) return detail
  if (Array.isArray(detail)) {
    const lines = detail.slice(0, 4).map(item => {
      if (!item || typeof item !== 'object') return String(item ?? '')
      const loc = Array.isArray((item as any).loc)
        ? (item as any).loc.filter((part: unknown) => part !== 'body').join('.')
        : ''
      const msg = String((item as any).msg || (item as any).message || '')
      return loc && msg ? `${loc}: ${msg}` : (msg || loc)
    }).filter(Boolean)
    if (lines.length) return lines.join('; ')
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    return String((detail as { message?: unknown }).message || `HTTP ${status}`)
  }
  return `HTTP ${status}`
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...authHeaders(), ...options?.headers },
    ...options,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }))
    const message = errorText(err.detail, res.status)
    // Only a rejected SurgicalAI session logs the user out. A 401 from a
    // provider (GitHub, OpenAI, and the rest) must stay on the page that
    // sent it, or Settings closes and the error flashes past.
    const sessionRejected = message === 'Not authenticated' || message === 'Invalid or expired token'
    if (res.status === 401 && sessionRejected && getAuthToken()) {
      try { localStorage.removeItem('surgicalai-auth') } catch {}
      window.location.replace('/')
    }
    const hdr = Number(res.headers.get('Retry-After'))
    const retryAfter = Number(err?.retry_after) || (Number.isFinite(hdr) && hdr > 0 ? hdr : undefined)
    throw new ApiError(message, res.status, retryAfter)
  }
  return res.json()
}

/** Axios-like client for use in auth flows (open endpoints that don't need token). */
export const apiClient = {
  get: async (path: string) => {
    const url = (import.meta.env.VITE_API_URL ?? '') + path
    const res = await fetch(url, { headers: { 'Content-Type': 'application/json' } })
    const data = await res.json()
    if (!res.ok) throw { response: { data } }
    return { data }
  },
  post: async (path: string, body: any) => {
    const url = (import.meta.env.VITE_API_URL ?? '') + path
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    const data = await res.json()
    if (!res.ok) throw { response: { data } }
    return { data }
  },
}

// Settings
export interface ResolvedChange { id: string; state: 'skipped' | 'dismissed' | 'superseded' | 'already_applied'; by: string; reason: string }

export const api = {
  settings: {
    get: () => request<any>('/settings'),
    update: (data: any) => request('/settings', { method: 'POST', body: JSON.stringify(data) }),
    verifyKey: (key: string) => request('/settings/verify-key', { method: 'POST', body: JSON.stringify({ key }) }),
    verifyAnthropicKey: (key: string) => request('/settings/verify-anthropic-key', { method: 'POST', body: JSON.stringify({ key }) }),
    getModels: () => request<any>('/settings/models'),
    geminiStatus: () => request<any>('/settings/gemini-status'),
    verifyGeminiKey: (key: string) => request('/settings/verify-gemini-key', { method: 'POST', body: JSON.stringify({ key }) }),
    // xAI Grok — mirrors the Gemini/Anthropic wrappers above. Each new wrapper
    // emits a clientLog event so the browser side of the Grok flow lands in the
    // downloadable debug log, exactly like the upload paths in ChatPanel.tsx.
    // NOTE: clientLog is loaded via a lazy dynamic import, not a top-level
    // one — lib/clientLog.ts imports API_BASE/getAuthToken from THIS file, so a
    // static import here would create a circular module dependency (this file's
    // own header comment calls out avoiding exactly that). _log() never throws
    // and never blocks the request.
    grokStatus: () => { _log('grok_status_fetch'); return request<any>('/settings/grok-status') },
    verifyGrokKey: (key: string) => {
      _log('grok_key_verify_submitted', { keyLength: key.length })
      return request('/settings/verify-grok-key', { method: 'POST', body: JSON.stringify({ key }) })
    },
    browseDirectory: () => request<any>('/settings/browse-directory', { method: 'POST' }),
    localAgent: () => request<{ enabled: boolean; helper: boolean; rules: string[] }>('/settings/local-agent'),
    saveLocalAllowlist: (rules: string[]) => request('/settings/local-allowlist', { method: 'PUT', body: JSON.stringify({ rules }) }),
    semantic: () =>
      request<{
        enabled: boolean; model: string; label: string; size_gb: number
        ollama_reachable: boolean; installed: boolean
        repos: { id: string; name: string; state: string; indexed: number; todo: number; chunks: number }[]
      }>('/settings/semantic'),
    setSemantic: (enabled: boolean) =>
      request<{
        enabled: boolean; model: string; label: string; size_gb: number
        ollama_reachable: boolean; installed: boolean
        repos: { id: string; name: string; state: string; indexed: number; todo: number; chunks: number }[]
      }>('/settings/semantic', { method: 'POST', body: JSON.stringify({ enabled }) }),
    ollamaCatalog: (baseUrl: string) =>
      request<{
        reachable: boolean
        base_url: string
        detail?: string
        system_ram_gb: number | null
        models: {
          warning?: string
          id: string
          label: string
          description: string
          uncensored: boolean
          large: boolean
          min_ram_gb: number
          tools: boolean
          size_gb: number
          installed: boolean
          aliases?: string[]
          max_ctx?: number
          ctx_min?: number
          ctx_safe_max?: number
        }[]
      }>(`/settings/ollama/catalog?base_url=${encodeURIComponent(baseUrl)}`),
    ollamaPull: async (
      name: string,
      baseUrl: string,
      onProgress: (p: { status: string; digest?: string; total?: number; completed?: number }) => void,
      signal?: AbortSignal,
    ): Promise<void> => {
      const res = await fetch(`${BASE}/settings/ollama/pull`, {
        method: 'POST',
        signal,
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ name, base_url: baseUrl }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }))
        throw new Error(err.detail || `HTTP ${res.status}`)
      }
      const reader = res.body!.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        const lines = buf.split('\n')
        buf = lines.pop() ?? ''
        for (const line of lines) {
          if (!line.trim()) continue
          let evt: any
          try {
            evt = JSON.parse(line)
          } catch {
            continue
          }
          if (evt.error) throw new Error(evt.error)
          onProgress(evt)
        }
      }
    },
  },
  chat: {
    engineerPrompt: async (
      data: { draft: string; provider: 'anthropic' | 'openai'; session_id: string; file_ids?: string[]; pastes?: string[] },
      signal: AbortSignal, onText?: () => void,
    ) => {
      const res = await fetch(`${BASE}/chat/prompt-engineer`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify(data), signal,
      })
      if (!res.ok || !res.body) {
        const err = await res.json().catch(() => ({}))
        throw new ApiError(errorText(err.detail, res.status), res.status)
      }
      return readRewrite(res.body, onText)
    },
    createSession: (data: any) => request<any>('/chat/sessions', { method: 'POST', body: JSON.stringify(data) }),
    getSessions: () => request<any[]>('/chat/sessions'),
    getCost: (sessionId: string) => request<import('../lib/chatCost').SessionCost>(`/chat/sessions/${sessionId}/cost`),
    contextUsage: (
      data: {
        session_id: string
        message: string
        mode?: 'edit' | 'ask' | 'plan' | 'agent'
        enable_web_research?: boolean
      },
      signal?: AbortSignal,
    ) =>
      request<import('../lib/contextUsage').ContextUsageReport>('/chat/context-usage', {
        method: 'POST',
        body: JSON.stringify(data),
        signal,
      }),
    getMessages: async (sessionId: string) => {
      const msgs = await request<any[]>(`/chat/sessions/${sessionId}/messages`)
      return msgs.map((message) => (
        message && Array.isArray(message._tools)
          ? { ...message, _tools: hydrateToolRows(message._tools) }
          : message
      ))
    },
    send: (data: any) => request<any>('/chat/send', { method: 'POST', body: JSON.stringify(data) }),
    deleteSession: (id: string) => request(`/chat/sessions/${id}`, { method: 'DELETE' }),
    getActivePlan: (sessionId: string) =>
      request<{
        plan_id?: string | null
        run_id: string | null
        phase: string
        tasks: import('../types').PlanTask[]
        markdown?: string
        title?: string
        version?: number | null
      }>(
        `/chat/plans/active?session_id=${encodeURIComponent(sessionId)}`,
      ),
    searchPlans: (q = '', limit = 20) =>
      request<Array<{
        id: string
        session_id: string
        title: string
        chat_title: string
        orphaned: boolean
        version: number
        updated_at?: string
        phase: string
        task_total: number
        task_done: number
        snippet: string
      }>>(
        `/chat/plans?q=${encodeURIComponent(q)}&limit=${limit}`,
      ),
    getPlan: (planId: string) =>
      request<{
        plan_id: string
        session_id: string
        chat_title: string
        orphaned: boolean
        run_id: string | null
        phase: string
        tasks: import('../types').PlanTask[]
        markdown: string
        title: string
        version: number | null
        missing_files: string[]
        repository_id?: string
        repository_name?: string
        repository_available?: boolean
      }>(`/chat/plans/${encodeURIComponent(planId)}`),
    continuePlan: (planId: string, repositoryId?: string) =>
      request<{ session_id: string; plan_id: string; repository_id: string | null }>(
        `/chat/plans/${encodeURIComponent(planId)}/continue`,
        {
          method: 'POST',
          ...(repositoryId ? { body: JSON.stringify({ repository_id: repositoryId }) } : {}),
        },
      ),
    exportPlan: async (sessionId: string, filename = 'plan.md', planId?: string) => {
      const query = planId
        ? `plan_id=${encodeURIComponent(planId)}`
        : `session_id=${encodeURIComponent(sessionId)}`
      const res = await fetch(
        `${BASE}/chat/plans/export?${query}`,
        { headers: { ...authHeaders() } },
      )
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }))
        throw new Error(err.detail || `HTTP ${res.status}`)
      }
      const blob = await res.blob()
      saveBlob(blob, filename)
    },
    /** Sidebar multi-select: one round-trip instead of N sequential DELETEs. */
    deleteSessions: (ids: string[]) =>
      request<{ ok: boolean; deleted: string[]; errors: { id: string; status: number; detail: string }[] }>(
        '/chat/sessions/bulk-delete',
        { method: 'POST', body: JSON.stringify({ ids }) },
      ),
    renameSession: (id: string, title: string) => request(`/chat/sessions/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) }),
    getGithubTarget: (sessionId: string) =>
      request<import('../types').GitHubTargetState>(`/chat/sessions/${sessionId}/github-target`),
    setGithubTarget: (sessionId: string, body: { owner: string; repo: string; branch: string }) =>
      request<{ ok: boolean; target: import('../types').GitHubTarget | null }>(
        `/chat/sessions/${sessionId}/github-target`,
        { method: 'PATCH', body: JSON.stringify(body) },
      ),
    search: (q: string) => request<any[]>(`/chat/search?q=${encodeURIComponent(q)}`),
    getCreditPause: (sessionId: string) =>
      request<{
        active: boolean
        pause: any | null
        credits_ok: boolean | null
        probe_error?: string | null
        message?: string
      }>(`/chat/credit-pause/${sessionId}`),
    probeCreditPause: (pauseId: string) =>
      request<{ pause: any; credits_ok: boolean; probe_error?: string | null }>(
        `/chat/credit-pause/${pauseId}/probe`,
        { method: 'POST', body: JSON.stringify({}) },
      ),
    dismissCreditPause: (pauseId: string) =>
      request<{ ok: boolean }>(`/chat/credit-pause/${pauseId}/dismiss`, {
        method: 'POST',
        body: JSON.stringify({}),
      }),
    /** Resume a saved plan after Anthropic credits are restored (SSE). */
    resumeCreditPause: (
      pauseId: string,
      onProgress: (msg: string) => void,
      onToken: (token: string) => void,
      onResult: (result: any) => void,
      onDone: (fullText: string, model?: string) => void,
      onError: (err: string) => void,
      onCreditPaused?: (info: any) => void,
      onToolActivity?: (ev: ToolActivityEvent) => void,
    ): AbortController => {
      const controller = new AbortController()
      const tokens: string[] = []
      let doneCalled = false
      let _modelUsed = ''
      const fireDone = () => {
        if (doneCalled) return
        doneCalled = true
        onDone(tokens.join(''), _modelUsed)
      }
      fetch(`${BASE}/chat/credit-pause/${pauseId}/resume`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({}),
        signal: controller.signal,
      }).then(async res => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }))
          onError(typeof err.detail === 'string' ? err.detail : (err.detail?.message || `HTTP ${res.status}`))
          fireDone()
          return
        }
        const reader = res.body!.getReader()
        const decoder = new TextDecoder()
        let lineBuffer = ''
        const pump = (): any => reader.read().then(({ done, value }) => {
          if (done) { fireDone(); return }
          lineBuffer += decoder.decode(value, { stream: true })
          const parts = lineBuffer.split('\n')
          lineBuffer = parts.pop() ?? ''
          for (const line of parts) {
            if (!line.startsWith('data: ')) continue
            try {
              const chunk = JSON.parse(line.slice(6))
              if (chunk.type === 'progress') onProgress(chunk.content)
              else if (chunk.type === 'token' || chunk.type === 'chat') {
                tokens.push(chunk.content); onToken(chunk.content)
              } else if (chunk.type === 'smart_result') {
                const result = JSON.parse(chunk.content)
                if (chunk.model) { _modelUsed = chunk.model; result._model = chunk.model }
                onResult(result)
              } else if (chunk.type === 'done') {
                if (chunk.model) _modelUsed = chunk.model
                fireDone()
              }               else if (chunk.type === 'error') onError(chunk.content)
              else if (chunk.type === 'tool_activity') onToolActivity?.(chunk as ToolActivityEvent)
              else if (chunk.type === 'credit_paused') onCreditPaused?.(chunk.content)
            } catch { /* ignore partial SSE */ }
          }
          return pump()
        }).catch((e: any) => {
          if (e?.name !== 'AbortError') { onError(e.message); fireDone() }
        })
        return pump()
      }).catch(e => {
        if (e.name !== 'AbortError') { onError(e.message); fireDone() }
      })
      return controller
    },
  },
  repositories: {
    list: (includeRemoved = false) => request<import('../types').Repository[]>(`/repositories${includeRemoved ? '?include_removed=true' : ''}`),
    preview: (path: string) => request<import('../types').RepoPreview>(`/repositories/preview?path=${encodeURIComponent(path)}`),
    browseFs: (path: string) => request<{ path: string; parent: string; entries: { name: string; path: string }[] }>(`/repositories/fs?path=${encodeURIComponent(path)}`),
    browseNative: (path?: string) => request<{ path: string }>('/repositories/browse', { method: 'POST', body: JSON.stringify({ path: path || '' }) }),
    open: (path: string, name?: string) => request<import('../types').Repository>('/repositories/open', { method: 'POST', body: JSON.stringify({ path, name }) }),
    update: (id: string, body: Record<string, unknown>) => request<import('../types').Repository>(`/repositories/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
    remove: (id: string, permanent = false) => request(`/repositories/${id}${permanent ? '?permanent=true' : ''}`, { method: 'DELETE' }),
    status: (id: string) => request<{ id: string; missing: boolean; status: string; branch: string; dirty: boolean }>(`/repositories/${id}/status`),
    gitReadiness: (id: string) => request<{
      ok: boolean
      checks: { name: string; ok: boolean; detail: string }[]
      message: string
      fix_url: string
      auth?: string
      branch: string
      default_branch: string
    }>(`/repositories/${id}/git-readiness`),
    tree: (id: string) => request<import('../types').FileNode>(`/repositories/${id}/tree`),
    stage: (id: string, sessionId: string, path: string) => request<{ id: string; filename: string; kept_edits: boolean }>(`/repositories/${id}/stage`, { method: 'POST', body: JSON.stringify({ session_id: sessionId, path }) }),
  },
  processes: {
    list: (sessionId: string) => request<{ processes: import('../lib/processes').AgentProcessRow[] }>(`/processes?session_id=${encodeURIComponent(sessionId)}`),
    output: (id: string, since = 0) => request<{ text?: string; plain?: string; next_since?: number }>(`/processes/${id}/output?since=${since}`),
    stop: (id: string) => request(`/processes/${id}/stop`, { method: 'POST' }),
    clear: (id: string) => request(`/processes/${id}`, { method: 'DELETE' }),
    settings: () => request<{ enabled: boolean; allowlist: string[][] }>('/processes/settings'),
    saveSettings: (body: { enabled?: boolean; allowlist?: string[][] }) =>
      request('/processes/settings', { method: 'PUT', body: JSON.stringify(body) }),
  },
  previewProposal: {
    status: (sessionId: string) =>
      request<import('../lib/proposalPreview').ProposalStatus>(`/preview/project/proposal/status?session_id=${encodeURIComponent(sessionId)}`),
    start: (body: { sessionId: string; only?: string[]; confirm?: boolean }) =>
      request<import('../lib/proposalPreview').ProposalStatus>('/preview/project/proposal/start', {
        method: 'POST',
        body: JSON.stringify({ session_id: body.sessionId, only: body.only || [], confirm: !!body.confirm }),
      }),
    files: (sessionId: string, only: string[]) =>
      request<{ files: import('../lib/proposalPreview').ProposalFile[]; failures: string[] }>('/preview/project/proposal/files', {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId, only }),
      }),
    stop: (sessionId: string) =>
      request<import('../lib/proposalPreview').ProposalStatus>('/preview/project/proposal/stop', {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId }),
      }),
  },
  previewProject: {
    status: (sessionId: string, fileId?: string) => {
      const query = new URLSearchParams({ session_id: sessionId })
      if (fileId) query.set('file_id', fileId)
      return request<import('../lib/projectPreview').ProjectPreviewStatus>(`/preview/project/status?${query.toString()}`)
    },
    start: (body: { sessionId: string; fileId?: string; confirm_install?: boolean; reinstall?: boolean }) =>
      request<import('../lib/projectPreview').ProjectPreviewStatus>('/preview/project/start', {
        method: 'POST',
        body: JSON.stringify({
          session_id: body.sessionId,
          file_id: body.fileId || '',
          confirm_install: !!body.confirm_install,
          reinstall: !!body.reinstall,
        }),
      }),
    stop: (sessionId: string) =>
      request<import('../lib/projectPreview').ProjectPreviewStatus>('/preview/project/stop', {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId }),
      }),
  },
  files: {
    getTree: (root?: string) => request<any>(`/files/tree${root ? `?root=${encodeURIComponent(root)}` : ''}`),
    read: (path: string) => request<any>(`/files/read?path=${encodeURIComponent(path)}`),
    save: (path: string, content: string) => request('/files/save', { method: 'POST', body: JSON.stringify({ path, content }) }),
    getSymbols: (path: string) => request<any>(`/files/symbols?path=${encodeURIComponent(path)}`),
    listBackups: (path: string) => request<any[]>(`/files/backups?path=${encodeURIComponent(path)}`),
    restore: (file_path: string, backup_path: string) => request('/files/restore', { method: 'POST', body: JSON.stringify({ file_path, backup_path }) }),
  },
  changes: {
    get: (sessionId: string) => request<ChangeSnapshot>(`/surgical/changes/${sessionId}`),
    apply: (sessionId: string, body: { ids: string[]; save_to_folder: boolean; revision: string }) =>
      request<{ ok: boolean; receipt_id: string; files: { file: string; ok: boolean; error?: string }[]; saved: { conflicts: any[] } | null }>(
        `/surgical/changes/${sessionId}/apply`, { method: 'POST', body: JSON.stringify(body) }),
    saveReview: (sessionId: string) => request<{ files: ReviewFile[] }>(`/surgical/changes/${sessionId}/save-review`),
    save: (sessionId: string, body: { file_ids: string[]; only_ids: string[] | null }) =>
      request<{ applied: any[]; conflicts: any[]; skipped: any[] }>(`/surgical/changes/${sessionId}/save`, { method: 'POST', body: JSON.stringify(body) }),
    undo: (sessionId: string, receiptId: string) =>
      request<{ ok: boolean; files: { file: string; ok: boolean; error?: string }[] }>(
        `/surgical/changes/${sessionId}/undo`, { method: 'POST', body: JSON.stringify({ receipt_id: receiptId }) }),
    include: (sessionId: string, ids: string[]) =>
      request<{ ok: boolean }>(`/surgical/changes/${sessionId}/include`, { method: 'POST', body: JSON.stringify({ ids }) }),
    setAside: (sessionId: string, ids: string[]) =>
      request<{ ok: boolean }>(`/surgical/changes/${sessionId}/set-aside`, { method: 'POST', body: JSON.stringify({ ids }) }),
  },
  surgical: {
    analyze: (data: any) => request<any>('/surgical/analyze', { method: 'POST', body: JSON.stringify(data) }),
    apply: (data: any) => request<any>('/surgical/apply', { method: 'POST', body: JSON.stringify(data) }),
    applyAll: (data: any) => request<any>('/surgical/apply-all', { method: 'POST', body: JSON.stringify(data) }),
    getHistory: (filePath?: string) => request<any[]>(`/surgical/history${filePath ? `?file_path=${encodeURIComponent(filePath)}` : ''}`),
    markApplied: (sessionId: string, changeId: string) =>
      request<any>(`/surgical/applied/${sessionId}/${encodeURIComponent(changeId)}`, { method: 'POST' }),
    unmarkApplied: (sessionId: string, changeId: string) =>
      request<any>(`/surgical/applied/${sessionId}/${encodeURIComponent(changeId)}`, { method: 'DELETE' }),
    getApplied: (sessionId: string) =>
      request<{ applied_ids: string[]; resolved?: ResolvedChange[] }>(`/surgical/applied/${sessionId}`),
    setResolution: (sessionId: string, changeId: string, state: 'skipped' | 'dismissed', reason = '') =>
      request<any>(`/surgical/resolutions/${sessionId}/${encodeURIComponent(changeId)}`, { method: 'POST', body: JSON.stringify({ state, reason }) }),
    changeProof: (sessionId: string, changeId: string) =>
      request<{ proven: boolean; state?: string; reason: string }>(`/surgical/proof/${sessionId}/${encodeURIComponent(changeId)}`),
    resolveByProof: (sessionId: string, changeId: string) =>
      request<{ ok: boolean; state: string }>(`/surgical/resolve/${sessionId}/${encodeURIComponent(changeId)}`, { method: 'POST' }),
    clearResolution: (sessionId: string, changeId: string) =>
      request<any>(`/surgical/resolutions/${sessionId}/${encodeURIComponent(changeId)}`, { method: 'DELETE' }),
  },
  git: {
    releaseReview: (sessionId: string, data: {branch: string; source: string; title: string; body: string; paths: string[]; request_id: string; answer_id: string}) =>
      request<{ok: boolean; detail: string; token?: string; command?: string}>(`/chat/sessions/${encodeURIComponent(sessionId)}/release-review`, {method: 'POST', body: JSON.stringify(data)}),
    releaseConfirm: (sessionId: string, token: string) =>
      request<{ok: boolean; detail: string; branch?: string; commit?: string; pr_url?: string}>(`/chat/sessions/${encodeURIComponent(sessionId)}/release-confirm`, {method: 'POST', body: JSON.stringify({token})}),
    releaseStatus: (sessionId: string, branch: string, commit: string) =>
      request<{ ok: boolean; detail: string }>(`/chat/sessions/${encodeURIComponent(sessionId)}/release-status?${new URLSearchParams({branch, commit})}`, { cache: 'no-store' }),
    status: (repoPath: string) => request<any>(`/git/status?repo_path=${encodeURIComponent(repoPath)}`),
    diff: (repoPath: string, filePath?: string) => request<any>(`/git/diff?repo_path=${encodeURIComponent(repoPath)}${filePath ? `&file_path=${encodeURIComponent(filePath)}` : ''}`),
    commit: (data: any) => request('/git/commit', { method: 'POST', body: JSON.stringify(data) }),
    log: (repoPath: string) => request<any[]>(`/git/log?repo_path=${encodeURIComponent(repoPath)}`),
  },

  stream: {
    chat: (data: any, onChunk: (chunk: StreamChunk) => void, onDone: (fullText: string) => void, onError: (err: string) => void): AbortController => {
      const controller = new AbortController()
      const fullText: string[] = []
      let doneCalled = false
      const fireDone = () => { if (!doneCalled) { doneCalled = true; onDone(fullText.join('')) } }

      fetch(`${BASE}/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify(data),
        signal: controller.signal,
      }).then(async res => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }))
          onError(err.detail || `HTTP ${res.status}`)
          fireDone()
          return
        }
        const reader = res.body!.getReader()
        const decoder = new TextDecoder()

        const pump = () => reader.read().then(({ done, value }) => {
          if (done) { fireDone(); return }
          const text = decoder.decode(value, { stream: true })
          const lines = text.split('\n')
          for (const line of lines) {
            if (line.startsWith('data: ')) {
              try {
                const chunk: StreamChunk = JSON.parse(line.slice(6))
                if (chunk.type === 'token') { fullText.push(chunk.content); onChunk(chunk) }
                else if (chunk.type === 'done') { fireDone() }
                else if (chunk.type === 'error') { onError(chunk.content) }
                else { onChunk(chunk) }
              } catch {}
            }
          }
          pump()
        }).catch(e => { if (e.name !== 'AbortError') { onError(e.message); fireDone() } })

        pump()
      }).catch(e => { if (e.name !== 'AbortError') { onError(e.message); fireDone() } })

      return controller
    },

    smart: (
      data: { session_id: string; message: string; file_ids?: string[]; mode?: 'edit' | 'ask' | 'plan' | 'agent'; force_tasks?: boolean; enable_web_research?: boolean; qa_retry?: boolean; answer_to?: { decisionId: string; runId?: string } },
      onProgress: (msg: string) => void,
      onToken: (token: string) => void,
      onResult: (result: any) => void,
      onDone: (fullText: string, model?: string) => void,
      onError: (err: string) => void,
      onThinking?: SmartStreamHandlers['onThinking'] | SmartStreamHandlers,
      onCompacting?: SmartStreamHandlers['onCompacting'],
      onEditStart?: SmartStreamHandlers['onEditStart'],
      onEditEnd?: SmartStreamHandlers['onEditEnd'],
      onTask?: SmartStreamHandlers['onTask'],
      onFileNeeded?: SmartStreamHandlers['onFileNeeded'],
      onFileCleared?: SmartStreamHandlers['onFileCleared'],
      onWebSearch?: SmartStreamHandlers['onWebSearch'],
      onDoneSources?: SmartStreamHandlers['onDoneSources'],
      onCreditPaused?: SmartStreamHandlers['onCreditPaused'],
      onPlan?: SmartStreamHandlers['onPlan'],
      onAwsCli?: SmartStreamHandlers['onAwsCli'],
      onAwsApproval?: SmartStreamHandlers['onAwsApproval'],
      onPreviewCheck?: SmartStreamHandlers['onPreviewCheck'],
      onEditLive?: SmartStreamHandlers['onEditLive'],
      onMcpApproval?: SmartStreamHandlers['onMcpApproval'],
      onMcpCall?: SmartStreamHandlers['onMcpCall'],
      onSteer?: (event: { type: string; id?: string; text?: string }) => void,
      onGitCli?: SmartStreamHandlers['onGitCli'],
      onGitApproval?: SmartStreamHandlers['onGitApproval'],
      onGitStep?: SmartStreamHandlers['onGitStep'],
      onGitResult?: SmartStreamHandlers['onGitResult'],
      onToolActivity?: SmartStreamHandlers['onToolActivity'],
      onLocalCli?: SmartStreamHandlers['onLocalCli'],
      onLocalApproval?: SmartStreamHandlers['onLocalApproval'],
      onPhase?: (phase: string) => void,
      onQaNote?: (note: any) => void,
      onQaProgress?: (event: any) => void,
      onQaDone?: (event: any) => void,
      onSessionFilesRefresh?: () => void,
    ): SteerStream => {
      // After onError: a SmartStreamHandlers object or the positional optional
      // callbacks (ChatPanel / mobile).
      if (onThinking && typeof onThinking === 'object') {
        ({
          onThinking, onCompacting, onEditStart, onEditEnd, onTask,
          onFileNeeded, onFileCleared, onWebSearch, onDoneSources,
          onCreditPaused, onPlan, onAwsCli, onAwsApproval, onPreviewCheck,
          onEditLive, onMcpApproval, onMcpCall, onSteer,           onGitCli, onGitApproval,
          onGitStep, onGitResult, onToolActivity,
          onLocalCli, onLocalApproval, onPhase, onQaNote, onQaProgress, onQaDone,
          onSessionFilesRefresh,
        } = onThinking)
      }
      const controller = attachSteer(new AbortController(), () => sendToServer)
      let tap = tapStreamStart(data.session_id, { kind: 'smart', mode: data.mode, message: data.message }, controller.signal)
      let observingBuild = false
      const tokens: string[] = []
      const turn = turnGuard(controller.signal)
      const fail = (message: string) => {
        if (turn.finish() === 'ignore') return
        tap.end('error')
        onError(message)
      }
      let _modelUsed = ''
      // Back-channel sender, populated once the WS opens (null on HTTP/SSE).
      let sendToServer: ((msg: unknown) => void) | null = null
      const fireDone = (sources?: any[]) => {
        const outcome = turn.finish()
        if (outcome === 'ignore') return
        if (outcome === 'interrupted') {
          tap.end('error')
          onError('Review interrupted before a final result. Follow-ups are paused.')
          return
        }
        tap.end('done')
        if (sources?.length) onDoneSources?.(sources)
        onDone(tokens.join(''), _modelUsed)
      }

      // Transport-independent SSE line handler — shared by WS and fetch paths.
      const processLine = (line: string) => {
        if (!turn.live() || !line.startsWith('data: ')) return
        let chunk: StreamEvent
        try {
          chunk = JSON.parse(line.slice(6))
        } catch {
          return
        }
        // A chat request can hand off to the same background supervisor as
        // the Build button. Switch once, not once per file or retry.
        if (!observingBuild && chunk.type === 'progress' && chunk.build_file === true) {
          observingBuild = true
          tap.end('done')
          tap = tapStreamStart(data.session_id, { kind: 'plan' }, controller.signal)
        }
        tap.chunk(chunk)
        if (chunk.type === 'qa_progress') turn.progress()
        if (chunk.type === 'qa_done') turn.reviewed()
        const handlers: StreamHandlers = {
          onProgress,
          pushToken: (token) => { tokens.push(token); onToken(token) },
          onResult: result => {
            if (result?.qa_status === 'pending') turn.progress()
            else turn.reviewed()
            onResult(result)
          },
          noteModel: (model) => { _modelUsed = model },
          fireDone,
          onError: fail,
          onCreditPaused,
          onWebSearch,
          onThinking: typeof onThinking === 'function' ? onThinking : undefined,
          onCompacting,
          onEditStart,
          onEditEnd,
          onEditLive,
          onFileNeeded,
          onFileCleared,
          onAwsCli,
          onAwsApproval,
          onGitCli,
          onGitApproval,
          onGitStep,
          onGitResult,
          onLocalCli,
          onLocalApproval,
          onToolActivity,
          onPreviewCheck,
          onMcpApproval,
          onMcpCall,
          onSteer,
          onTask,
          onPlan,
          onPhase,
          onQaNote,
          onQaProgress,
          onQaDone,
          onSessionFilesRefresh,
          setSteerLive: (live) => setSteerLive(controller, live),
          getSendToServer: () => sendToServer,
        }
        try {
          dispatchStreamChunk(chunk, handlers)
        } catch {}
      }

      // HTTP/SSE transport (also the fallback when the WS never opens).
      const payload = { ...data, client_sent_at: Date.now() }
      const runViaFetch = () => {
        fetch(`${BASE}/chat/smart-stream`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...authHeaders() },
          body: JSON.stringify(payload),
          signal: controller.signal,
        }).then(async res => {
          if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }))
            fail(err.detail || `HTTP ${res.status}`)
            return
          }
          const reader = res.body!.getReader()
          const decoder = new TextDecoder()
          let lineBuffer = ''

          const pump = () => reader.read().then(({ done, value }) => {
            if (done) { fireDone(); return }
            lineBuffer += decoder.decode(value, { stream: true })
            const parts = lineBuffer.split('\n')
            lineBuffer = parts.pop() ?? ''
            for (const line of parts) {
              processLine(line.trimEnd())
            }
            pump()
          }).catch(e => { if (e.name !== 'AbortError') fail(e.message) })

          pump()
        }).catch(e => { if (e.name !== 'AbortError') fail(e.message) })
      }

      // WebSocket-first (removes Railway's 15-min transport wall); on a
      // connect-time failure only, transparently fall back to HTTP/SSE.
      if (typeof WebSocket !== 'undefined') {
        streamViaWS('/chat/ws/smart-stream', payload, controller, processLine, fireDone, runViaFetch,
          (send) => { sendToServer = send })
      } else {
        runViaFetch()
      }

      return controller
    },

    // v1.4: execute one planned task in its own short-lived SSE stream.
    // The client calls this once per task, in sequence, after /smart-stream
    // returns the plan. Routes task lifecycle events to the same UI handlers.
    executeTask: (
      data: { session_id: string; run_id: string; task_id: string },
      onProgress: (msg: string) => void,
      onResult: (result: any) => void,
      onDone: () => void,
      onError: (err: string) => void,
      onTask: (event: any) => void,
      // Anthropic credit exhaustion mid agent task (parity with smart()).
      onCreditPaused?: (info: any) => void,
      onSteer?: (event: { type: string; id?: string; text?: string }) => void,
      onToolActivity?: (ev: ToolActivityEvent) => void,
    ): SteerStream => {
      let sendToServer: ((msg: unknown) => void) | null = null
      const controller = attachSteer(new AbortController(), () => sendToServer)
      const tap = tapStreamStart(data.session_id, { kind: 'task', taskId: data.task_id, runId: data.run_id }, controller.signal)
      let doneCalled = false
      const fireDone = () => { if (!doneCalled) { doneCalled = true; tap.end('done'); onDone() } }

      // Transport-independent SSE line handler — shared by WS and fetch paths.
      const processLine = (line: string) => {
        if (!line.startsWith('data: ')) return
        try {
          const chunk = JSON.parse(line.slice(6))
          tap.chunk(chunk)
          if (chunk.type === 'smart_result') onResult(JSON.parse(chunk.content))
          else if (chunk.type === 'done') fireDone()
          else if (chunk.type === 'error') onError(chunk.content)
          else if (chunk.type === 'tool_activity') onToolActivity?.(chunk as ToolActivityEvent)
          else if (chunk.type === 'credit_paused') {
            const info = (chunk.content && typeof chunk.content === 'object')
              ? chunk.content
              : (typeof chunk.content === 'string'
                  ? (() => { try { return JSON.parse(chunk.content) } catch { return { message: chunk.content } } })()
                  : chunk)
            onCreditPaused?.(info)
          }
          else if (chunk.type === 'build_message') {
            try {
              window.dispatchEvent(new CustomEvent('sai-build-message', {
                detail: { sessionId: chunk.session_id },
              }))
            } catch { /* noop */ }
          }
          else if (chunk.type === 'steer_ready') { setSteerLive(controller, true); onSteer?.(chunk) }
          else if (chunk.type === 'steer_closed') { setSteerLive(controller, false); onSteer?.(chunk) }
          else if (chunk.type === 'steer_applied' || chunk.type === 'steer_unapplied') onSteer?.(chunk)
          else if (
            chunk.type === 'task_start' || chunk.type === 'task_progress' ||
            chunk.type === 'task_thinking' ||
            chunk.type === 'task_done' || chunk.type === 'task_blocked' ||
            chunk.type === 'task_cancelled' || chunk.type === 'tasks_complete'
          ) {
            if (chunk.type === 'task_progress') onProgress(chunk.content)
            onTask(chunk)
          }
        } catch {}
      }

      // HTTP/SSE transport (also the fallback when the WS never opens).
      const runViaFetch = () => {
        fetch(`${BASE}/chat/execute-task`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...authHeaders() },
          body: JSON.stringify(data),
          signal: controller.signal,
        }).then(async res => {
          if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }))
            onError(err.detail || `HTTP ${res.status}`)
            fireDone()
            return
          }
          const reader = res.body!.getReader()
          const decoder = new TextDecoder()
          let lineBuffer = ''

          const pump = () => reader.read().then(({ done, value }) => {
            if (done) { fireDone(); return }
            lineBuffer += decoder.decode(value, { stream: true })
            const parts = lineBuffer.split('\n')
            lineBuffer = parts.pop() ?? ''
            for (const line of parts) processLine(line.trimEnd())
            pump()
          }).catch(e => { if (e.name !== 'AbortError') { onError(e.message); fireDone() } })

          pump()
        }).catch(e => { if (e.name !== 'AbortError') { onError(e.message); fireDone() } })
      }

      // WebSocket-first (removes Railway's 15-min transport wall); on a
      // connect-time failure only, transparently fall back to HTTP/SSE.
      if (typeof WebSocket !== 'undefined') {
        streamViaWS('/chat/ws/execute-task', data, controller, processLine, fireDone, runViaFetch,
          (send) => { sendToServer = send })
      } else {
        runViaFetch()
      }

      return controller
    },

    surgical: (data: any, onProgress: (msg: string) => void, onResult: (result: any) => void, onError: (err: string) => void): AbortController => {
      const controller = new AbortController()

      fetch(`${BASE}/surgical/analyze-stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify(data),
        signal: controller.signal,
      }).then(async res => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }))
          onError(err.detail || `HTTP ${res.status}`)
          return
        }
        const reader = res.body!.getReader()
        const decoder = new TextDecoder()
        let lineBuffer = ''

        const processLine = (line: string) => {
          if (!line.startsWith('data: ')) return
          try {
            const chunk: StreamChunk = JSON.parse(line.slice(6))
            if (chunk.type === 'progress') { onProgress(chunk.content) }
            else if (chunk.type === 'result') { onResult(JSON.parse(chunk.content)) }
            else if (chunk.type === 'error') { onError(chunk.content) }
          } catch {}
        }

        const pump = () => reader.read().then(({ done, value }) => {
          if (done) return
          lineBuffer += decoder.decode(value, { stream: true })
          const parts = lineBuffer.split('\n')
          lineBuffer = parts.pop() ?? ''
          for (const line of parts) {
            processLine(line.trimEnd())
          }
          pump()
        }).catch(e => { if (e.name !== 'AbortError') onError(e.message) })

        pump()
      }).catch(e => { if (e.name !== 'AbortError') onError(e.message) })

      return controller
    },

    /** Chat Plan Implement — forced_edit_plan + coverage. Never uses task_plan. */
    stopBuild: (runId: string) =>
      request<{ ok: boolean }>(`/chat/builds/${runId}/stop`, { method: 'POST', body: JSON.stringify({}) }),

    /** Reattach to a running/recent supervisor build (SSE). */
    attachBuild: (
      sessionId: string,
      runId: string,
      onPlan: (event: any) => void,
      onDone: () => void,
      onError: (err: string) => void,
      after = 0,
    ): AbortController => {
      const controller = new AbortController()
      const tap = tapStreamStart(sessionId, { kind: 'plan', runId }, controller.signal)
      let doneCalled = false
      let lastBseq = after
      const fireDone = () => { if (!doneCalled) { doneCalled = true; tap.end('done'); onDone() } }

      const processChunk = (chunk: any) => {
        if (typeof chunk?.bseq === 'number') lastBseq = chunk.bseq
        tap.chunk(chunk)
        if (chunk.type === 'done') fireDone()
        else if (chunk.type === 'error') onError(String(chunk.content || 'Build error'))
        else onPlan(chunk)
      }

      const readOnce = async (failures: number) => {
        if (doneCalled) return
        const before = lastBseq
        try {
          const res = await fetch(`${BASE}/chat/builds/${runId}/events?after=${lastBseq}`, {
            method: 'GET',
            headers: { ...authHeaders() },
            signal: controller.signal,
          })
          if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }))
            onError(typeof err.detail === 'string' ? err.detail : `HTTP ${res.status}`)
            fireDone()
            return
          }
          const reader = res.body!.getReader()
          const decoder = new TextDecoder()
          let lineBuffer = ''
          while (true) {
            const { done, value } = await reader.read()
            if (done) break
            lineBuffer += decoder.decode(value, { stream: true })
            const parts = lineBuffer.split('\n')
            lineBuffer = parts.pop() ?? ''
            for (const line of parts) {
              if (!line.startsWith('data: ')) continue
              try { processChunk(JSON.parse(line.slice(6))) } catch { /* noop */ }
            }
          }
          if (doneCalled) return
          const nextFailures = lastBseq > before ? 0 : failures + 1
          if (nextFailures >= 5) { fireDone(); return }
          const delay = Math.min(16000, 1000 * Math.pow(2, nextFailures))
          await new Promise(r => setTimeout(r, delay))
          await readOnce(nextFailures)
        } catch (e: any) {
          if (e?.name === 'AbortError') return
          const nextFailures = failures + 1
          if (nextFailures >= 5) { onError(e.message); fireDone(); return }
          await new Promise(r => setTimeout(r, Math.min(16000, 1000 * Math.pow(2, nextFailures))))
          await readOnce(nextFailures)
        }
      }
      readOnce(0)
      return controller
    },

    implementPlan: (
      sessionId: string,
      runId: string,
      onProgress: (msg: string) => void,
      onResult: (result: any) => void,
      onDone: () => void,
      onError: (err: string) => void,
      onPlan?: (event: any) => void,
      onBuildMessage?: () => void,
      onToolActivity?: (ev: ToolActivityEvent) => void,
    ): AbortController => {
      const controller = new AbortController()
      const tap = tapStreamStart(sessionId, { kind: 'plan', runId }, controller.signal)
      let doneCalled = false
      let lastBseq = 0
      const fireDone = () => { if (!doneCalled) { doneCalled = true; tap.end('done'); onDone() } }

      const processChunk = (chunk: any) => {
        if (typeof chunk?.bseq === 'number') lastBseq = chunk.bseq
        tap.chunk(chunk)
        if (chunk.type === 'progress') onProgress(chunk.content)
        else if (chunk.type === 'smart_result') {
          if (chunk.bseq != null) return
          onResult(JSON.parse(chunk.content))
        } else if (chunk.type === 'build_message') onBuildMessage?.()
        else if (chunk.type === 'tool_activity') onToolActivity?.(chunk as ToolActivityEvent)
        else if (chunk.type === 'done') fireDone()
        else if (chunk.type === 'error') onError(chunk.content)
        else if (
          chunk.type === 'plan_ready' || chunk.type === 'plan_updated' ||
          chunk.type === 'plan_unchanged' || chunk.type === 'plan_locked' ||
          chunk.type === 'plan_coverage' || chunk.type === 'plan_missing' ||
          chunk.type === 'plan_status' || chunk.type === 'plan_failed' || chunk.type === 'plan_step' ||
          chunk.type === 'plan_step_result' || chunk.type === 'build_paused' || chunk.type === 'plan_questions' ||
          chunk.type === 'build_deferred' || chunk.type === 'build_segment' ||
          chunk.type === 'build_message'
        ) onPlan?.(chunk)
      }

      const readSse = async (url: string, body?: object) => {
        const before = lastBseq
        const res = await fetch(url, {
          method: body ? 'POST' : 'GET',
          headers: { 'Content-Type': 'application/json', ...authHeaders() },
          body: body ? JSON.stringify(body) : undefined,
          signal: controller.signal,
        })
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }))
          onError(typeof err.detail === 'string' ? err.detail : (err.detail?.message || `HTTP ${res.status}`))
          fireDone()
          return { ok: false, advanced: false }
        }
        const reader = res.body!.getReader()
        const decoder = new TextDecoder()
        let lineBuffer = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          lineBuffer += decoder.decode(value, { stream: true })
          const parts = lineBuffer.split('\n')
          lineBuffer = parts.pop() ?? ''
          for (const line of parts) {
            if (!line.startsWith('data: ')) continue
            try { processChunk(JSON.parse(line.slice(6))) } catch { /* noop */ }
          }
        }
        return { ok: true, advanced: lastBseq > before }
      }

      const reattach = async (failures: number) => {
        if (failures >= 5 || doneCalled) { fireDone(); return }
        const delay = Math.min(16000, 1000 * Math.pow(2, failures))
        await new Promise(r => setTimeout(r, delay))
        try {
          const { ok, advanced } = await readSse(`${BASE}/chat/builds/${runId}/events?after=${lastBseq}`)
          if (!ok) { await reattach(failures + 1); return }
          if (!doneCalled) await reattach(advanced ? 0 : failures + 1)
        } catch (e: any) {
          if (e?.name === 'AbortError') return
          await reattach(failures + 1)
        }
      }

      readSse(`${BASE}/chat/plans/implement`, { session_id: sessionId, run_id: runId })
        .then(({ ok }) => {
          if (!ok) return
          if (!doneCalled) reattach(0)
          else fireDone()
        })
        .catch(e => { if (e.name !== 'AbortError') { onError(e.message); fireDone() } })

      return controller
    },
  },

  sessionFiles: {
    upload: (sessionId: string, data: { filename: string; content: string; language?: string; origin?: 'uploaded' | 'created'; base64_data?: string; file_type?: string }) =>
      request<any>(`/chat/${sessionId}/files`, { method: 'POST', body: JSON.stringify(data) }),
    /** Multipart upload — sends raw bytes, server converts HEIC→JPEG.
     *  Works on iOS Chrome / WKWebView where base64/canvas paths fail. */
    uploadMultipart: (sessionId: string, formData: FormData): Promise<any> => {
      const token = (() => {
        try {
          for (let i = 0; i < localStorage.length; i++) {
            const k = localStorage.key(i)
            if (k && k.startsWith('surgicalai-auth-') && k !== 'surgicalai-auth') {
              const d = JSON.parse(localStorage.getItem(k) || '')
              if (d?.token) return d.token
            }
          }
          const raw = localStorage.getItem('surgicalai-auth')
          if (!raw) return null
          const parsed = JSON.parse(raw)
          return parsed?.state?.token ?? parsed?.token ?? null
        } catch { return null }
      })()
      const headers: Record<string, string> = {}
      if (token) headers['Authorization'] = `Bearer ${token}`
      // Do NOT set Content-Type — browser must set it with the multipart boundary
      return fetch(`${BASE}/chat/${sessionId}/files/upload`, {
        method: 'POST',
        headers,
        body: formData,
      }).then(async res => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }))
          const hdr = Number(res.headers.get('Retry-After'))
          const retryAfter = Number(err?.retry_after) || (Number.isFinite(hdr) && hdr > 0 ? hdr : undefined)
          throw new ApiError(err.detail || `HTTP ${res.status}`, res.status, retryAfter)
        }
        return res.json()
      })
    },
    /** Bulk-import every code file from a local folder into this session
     *  (defaults to the configured workspace path when no path is given).
     *  Same sandboxing/ignore-lists/size limits as single-file upload;
     *  never overwrites files already edited in this session. */
    importFolder: (sessionId: string, path?: string) =>
      request<{
        imported_count: number
        imported: string[]
        skipped_edited: string[]
        skipped_too_large: string[]
        skipped_session_cap: string[]
        failed: { filename: string; reason: string }[]
        truncated: boolean
        folder: string
      }>(`/chat/${sessionId}/files/import-folder`, {
        method: 'POST',
        body: JSON.stringify(path ? { path } : {}),
      }),
    reconcileFolder: (sessionId: string, revisions: Record<string, string>, skipped: string[]) =>
      request<{ updated: string[]; held: string[]; busy: boolean }>(`/chat/${sessionId}/files/reconcile-folder`, {
        method: 'POST', body: JSON.stringify({ revisions, skipped }),
      }),
    reloadFolder: (sessionId: string, fileId: string) =>
      request<{ok: boolean}>(`/chat/${sessionId}/files/${requireFileId(fileId, 'reload this file')}/reload-folder`, { method: 'POST' }),
    apply: async (sessionId: string, fileIds?: string[], force = false, revision?: string, revisions?: Record<string, string>) => {
      const receipt = receiptFor(sessionId)
      const result = await request<import('../types').RepoApplyResult>(`/chat/${sessionId}/files/apply`, {
        method: 'POST',
        body: JSON.stringify({ file_ids: fileIds ?? null, force, revision, revisions }),
      })
      if (!force && fileIds?.length && revisions && !result.conflicts?.length && !result.skipped?.length &&
          fileIds.every(id => revisions[id] && result.applied?.some(f => f.id === id))) {
        receipt({ kind: 'folder', ids: result.applied.map(f => f.id) })
      } else receipt({ kind: 'invalidate' })
      return result
    },
    list: (sessionId: string) =>
      request<any[]>(`/chat/${sessionId}/files`),
    get: (sessionId: string, fileId: string) =>
      request<any>(`/chat/${sessionId}/files/${requireFileId(fileId, 'load this file')}`),
    previewUrl: (sessionId: string, fileId: string) =>
      request<{ url: string }>(
        `/chat/${sessionId}/files/${requireFileId(fileId, 'preview this file')}/preview-url`,
        { method: 'POST' },
      ),
    /** Resolve the full import graph (components + CSS + npm deps) for a live
     *  preview. Pass `content` to preview an unsaved/modified version. */
    previewBundle: (sessionId: string, fileId: string, content?: string, overrides?: Record<string, string>) =>
      request<any>(`/chat/${sessionId}/files/${requireFileId(fileId, 'preview this file')}/preview-bundle`, {
        method: 'POST',
        body: JSON.stringify({ ...(content != null ? { content } : {}), ...(overrides ? { overrides } : {}) }),
      }),
    update: async (sessionId: string, fileId: string, content: string, label?: string, expected_sha?: string, applied_ids?: string[], single_change?: unknown) => {
      const receipt = receiptFor(sessionId)
      const saved = await request<any>(`/chat/${sessionId}/files/${requireFileId(fileId, 'save this file')}`, { method: 'PUT', body: JSON.stringify({ content, label, expected_sha, applied_ids, ...(expected_sha ? { single_change } : {}) }) })
      if (saved?.ok === true && saved.id === fileId && expected_sha && applied_ids?.length) {
        receipt({kind: 'save', id: fileId, ids: applied_ids, content, disk: saved.written_to_disk === true})
      } else receipt({kind: 'invalidate'})
      return saved
    },
    undo: (sessionId: string, fileId: string) => {
      receiptFor(sessionId)({kind: 'invalidate'})
      return request<any>(`/chat/${sessionId}/files/${requireFileId(fileId, 'undo this file')}/undo`, { method: 'POST' })
    },
    /** Full, browsable edit history for a file — every past saved state, not just the last one. */
    listVersions: (sessionId: string, fileId: string) =>
      request<{ id: string; lines: number; symbol_count: number; label: string; created_at: string }[]>(
        `/chat/${sessionId}/files/${requireFileId(fileId, 'list versions')}/versions`
      ),
    restoreVersion: (sessionId: string, fileId: string, versionId: string) => {
      receiptFor(sessionId)({kind: 'invalidate'})
      return request<any>(`/chat/${sessionId}/files/${requireFileId(fileId, 'restore this version')}/versions/${versionId}/restore`, { method: 'POST' })
    },
    delete: (sessionId: string, fileId: string) =>
      request(`/chat/${sessionId}/files/${requireFileId(fileId, 'delete this file')}`, { method: 'DELETE' }),
    download: async (sessionId: string, fileId: string, filename: string) => {
      const file = await request<any>(`/chat/${sessionId}/files/${fileId}`)
      const blob = new Blob([file.content ?? ''], { type: 'text/plain' })
      saveBlob(blob, filename)
    },
  },

  auth: {
    getUsers: () => request<any[]>('/auth/users'),
    createUser: (data: any) => request<any>('/auth/users', { method: 'POST', body: JSON.stringify(data) }),
    deleteUser: (id: string) => request<any>(`/auth/users/${id}`, { method: 'DELETE' }),
    getPresence: () => request<any[]>('/auth/presence'),
    changePassword: (currentPassword: string, newPassword: string, confirmPassword: string) =>
      request<any>('/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
          confirm_password: confirmPassword,
        }),
      }),
  },

  context: {
    getMemory: (workspacePath: string) => request<ProjectMemory>(`/context/memory?workspace_path=${encodeURIComponent(workspacePath)}`),
    saveMemory: (data: any) => request<any>('/context/memory', { method: 'POST', body: JSON.stringify(data) }),
    getGlobalMemory: () => request<ProjectMemory>('/context/memory/global'),
    saveGlobalMemory: (content: string) => request<any>('/context/memory/global', { method: 'POST', body: JSON.stringify({ content }) }),
    getUserMemory: () => request<{ content: string; offline_content?: string; enabled: boolean }>('/context/memory/user'),
    clearUserMemory: () => request<any>('/context/memory/user', { method: 'DELETE' }),
    setUserMemoryEnabled: (enabled: boolean) => request<any>('/context/memory/user/enabled', { method: 'POST', body: JSON.stringify({ enabled }) }),
    getMemoryPresets: () => request<MemoryPreset[]>('/context/memory/presets'),
    getTemplates: () => request<PromptTemplate[]>('/context/templates'),
    createTemplate: (data: any) => request<any>('/context/templates', { method: 'POST', body: JSON.stringify(data) }),
    deleteTemplate: (id: string) => request<any>(`/context/templates/${id}`, { method: 'DELETE' }),
    getImpact: (symbolPath: string, filePath: string, workspacePath?: string) => request<ImpactAnalysis>(`/context/impact?symbol_path=${encodeURIComponent(symbolPath)}&file_path=${encodeURIComponent(filePath)}${workspacePath ? `&workspace_path=${encodeURIComponent(workspacePath)}` : ''}`),
    multiAnalyze: (data: any) => request<MultiFileAnalysis>('/context/multi-analyze', { method: 'POST', body: JSON.stringify(data) }),
  },

  linear: {
    status: () => request<any>('/linear/status'),
    connect: (token: string) => request<any>('/linear/connect', { method: 'POST', body: JSON.stringify({ token }) }),
    disconnect: () => request<any>('/linear/disconnect', { method: 'DELETE' }),
    teams: () => request<any>('/linear/teams'),
    issues: (params?: { team_id?: string; state?: string; limit?: number }) => {
      const q = new URLSearchParams()
      if (params?.team_id) q.set('team_id', params.team_id)
      if (params?.state) q.set('state', params.state)
      if (params?.limit) q.set('limit', String(params.limit))
      return request<any>(`/linear/issues?${q}`)
    },
    issue: (id: string) => request<any>(`/linear/issues/${id}`),
    complete: (id: string, comment?: string) => request<any>(`/linear/issues/${id}/complete`, { method: 'POST', body: JSON.stringify({ comment }) }),
  },
  deploy: {
    status: () => request<any>('/deploy/status'),
    poll: () => request<any>('/deploy/poll'),
  },
  tests: {
    detect: (sessionId: string) => request<any>(`/tests/detect/${sessionId}`),
    run: (sessionId: string, fileId?: string) => request<any>('/tests/run', { method: 'POST', body: JSON.stringify({ session_id: sessionId, file_id: fileId }) }),
    status: (runId: string) => request<any>(`/tests/status/${runId}`),
  },

  // v2.0: server-side task runner. start() hands run execution to the
  // backend supervisor; a non-ok response means the feature is disabled or
  // unavailable and the caller falls back to the browser-driven queue.
  runs: {
    start: (sessionId: string, runId: string) =>
      request<{ ok: boolean; mode: string; total?: number; pending?: number }>(
        '/runs/start', { method: 'POST', body: JSON.stringify({ session_id: sessionId, run_id: runId }) }),
    status: (sessionId: string, runId: string) =>
      request<{ active: boolean; enabled?: boolean; wave?: number; pending?: number; total?: number }>(
        `/runs/status?run_id=${encodeURIComponent(runId)}&session_id=${encodeURIComponent(sessionId)}`),
  },

  tasks: {
    list: (sessionId: string, runId?: string) =>
      request<import('../types').AgentTask[]>(`/tasks?session_id=${encodeURIComponent(sessionId)}${runId ? `&run_id=${encodeURIComponent(runId)}` : ''}`),
    cancel: (taskId: string) => request<any>(`/tasks/${taskId}/cancel`, { method: 'POST', body: JSON.stringify({}) }),
    cancelAll: (sessionId: string, runId?: string) =>
      request<any>('/tasks/cancel-all', { method: 'POST', body: JSON.stringify({ session_id: sessionId, run_id: runId }) }),
  },

  datalab: {
    /** Feature flag — UI hides all spreadsheet affordances when false. */
    enabled: () => request<{ enabled: boolean }>('/datalab/enabled'),
    /** Run a natural-language transform. Resolves to {ok, file?, qa, sql?, attempts, trail}. */
    transform: (sessionId: string, fileId: string, prompt: string) =>
      request<any>(`/datalab/${sessionId}/transform`, {
        method: 'POST',
        body: JSON.stringify({ file_id: fileId, prompt }),
      }),
    versions: (sessionId: string, fileId: string) =>
      request<any>(`/datalab/${sessionId}/versions/${fileId}`),
    /** Download the real binary (xlsx/csv) for a spreadsheet file row. */
    download: async (sessionId: string, fileId: string, filename: string) => {
      const res = await fetch(`${BASE}/datalab/${sessionId}/download/${fileId}`, {
        headers: { ...authHeaders() },
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }))
        throw new Error(err.detail || `HTTP ${res.status}`)
      }
      const blob = await res.blob()
      saveBlob(blob, filename)
    },
  },

  github: {
    status: () => request<any>('/github/status'),
    connect: (pat: string) => request<any>('/github/connect', { method: 'POST', body: JSON.stringify({ pat }) }),
    disconnect: () => request<any>('/github/disconnect', { method: 'DELETE' }),
    repos: () => request<any>('/github/repos'),
    branches: (owner: string, repo: string) => request<any>(`/github/repos/${owner}/${repo}/branches`),
    tree: (owner: string, repo: string, branch: string, path = '') =>
      request<any>(`/github/repos/${owner}/${repo}/tree?branch=${encodeURIComponent(branch)}&path=${encodeURIComponent(path)}`),
    load: (body: any) => request<any>('/github/load', { method: 'POST', body: JSON.stringify(body) }),
    commit: (body: any) => request<any>('/github/commit', { method: 'POST', body: JSON.stringify(body) }),
  },

  githubApp: {
    config: () => request<any>('/github-app/config'),
    installUrl: () => request<any>('/github-app/install-url'),
    status: () => request<any>('/github-app/status'),
    setTier: (installation_id: string, tier: string) =>
      request<any>('/github-app/permission-tier', { method: 'POST', body: JSON.stringify({ installation_id, tier }) }),
    disconnect: (installation_id: string) => request<any>(`/github-app/${installation_id}`, { method: 'DELETE' }),
    deviceStart: () => request<any>('/github-app/device/start', { method: 'POST' }),
    devicePoll: () => request<any>('/github-app/device/poll', { method: 'POST' }),
    deviceSync: () => request<any>('/github-app/device/sync', { method: 'POST' }),
    deviceDisconnect: () => request<any>('/github-app/device', { method: 'DELETE' }),
    repos: () => request<any>('/github-app/repos'),
    branches: (owner: string, repo: string) => request<any>(`/github-app/repos/${owner}/${repo}/branches`),
    tree: (owner: string, repo: string, branch: string, path: string) =>
      request<any>(`/github-app/repos/${owner}/${repo}/tree?branch=${encodeURIComponent(branch)}&path=${encodeURIComponent(path)}`),
    load: (body: any) => request<any>('/github-app/load', { method: 'POST', body: JSON.stringify(body) }),
    commit: (body: any) => request<any>('/github-app/commit', { method: 'POST', body: JSON.stringify(body) }),
  },

  vercel: {
    status: () => request<any>('/vercel/status'),
    connect: (token: string) => request<any>('/vercel/connect', { method: 'POST', body: JSON.stringify({ token }) }),
    disconnect: () => request<any>('/vercel/disconnect', { method: 'DELETE' }),
    projects: () => request<any>('/vercel/projects'),
    deployments: (projectId?: string, limit = 20) => {
      const q = new URLSearchParams({ limit: String(limit) })
      if (projectId) q.set('project_id', projectId)
      return request<any>(`/vercel/deployments?${q}`)
    },
    deployment: (id: string) => request<any>(`/vercel/deployments/${id}`),
    logs: (id: string, limit = 200) => request<any>(`/vercel/deployments/${id}/logs?limit=${limit}`),
  },

  mcp: {
    status: () => request<{
      available: boolean
      installed: boolean
      install_command: string
      connections: any[]
    }>('/mcp/status'),
    test: (body: Record<string, unknown>) =>
      request<{ ok: boolean; tools: { name: string; description: string }[]; error: string }>('/mcp/test', { method: 'POST', body: JSON.stringify(body) }),
    save: (body: Record<string, unknown>) =>
      request<any>('/mcp/connections', { method: 'POST', body: JSON.stringify(body) }),
    patch: (id: string, body: Record<string, unknown>) =>
      request<any>(`/mcp/connections/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }),
    remove: (id: string) =>
      request<any>(`/mcp/connections/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  },

  aws: {
    status: () => request<any>('/aws/status'),
    connect: (body: { access_key_id: string; secret_access_key: string; region: string; session_token?: string }) =>
      request<any>('/aws/connect', { method: 'POST', body: JSON.stringify(body) }),
    disconnect: () => request<any>('/aws/disconnect', { method: 'DELETE' }),
    exec: (command: string) => request<any>('/aws/exec', { method: 'POST', body: JSON.stringify({ command }) }),
  },
  railway: {
    status: () => request<any>('/railway/status'),
    connect: (token: string) => request<any>('/railway/connect', { method: 'POST', body: JSON.stringify({ token }) }),
    disconnect: () => request<any>('/railway/disconnect', { method: 'DELETE' }),
    projects: () => request<any>('/railway/projects'),
    projectDeployments: (projectId: string) => request<any>(`/railway/projects/${projectId}/deployments`),
  },
deployWatch: {
    vercel: (projectId?: string) =>
      request<any>(`/deploy-watch/vercel${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
    railway: (projectId?: string) =>
      request<any>(`/deploy-watch/railway${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
  },
}
// ─── Image Studio (GPT image generation & editing) ─────────────────────────
export interface ImageApplied {
  model?: string | null
  size?: string | null
  quality?: string | null
  background?: string | null
  output_format?: string | null
  action?: string | null
  revised_prompt?: string | null
}

export interface ImageStudioResult {
  ok: boolean
  image_base64?: string
  image_mime?: string
  text?: string
  error_code?: string
  detail?: string
  response_id?: string // OpenAI response id — chain follow-up edits onto it
  applied?: ImageApplied
  notes?: string[]
  cancellable?: boolean
}

export interface ImageCancelResult {
  ok: boolean
  found: boolean
  confirmed: boolean
  status?: string | null
  mode: string
}

/** Calls the Image Studio backend. Errors come back as { ok:false, detail }
 *  rather than thrown, except for network/auth failures thrown by request(). */
export function generateImage(body: {
  prompt: string
  model?: string // gpt-5.5 (default) | gpt-5.6-sol | gpt-5.6-terra | gpt-5.6-luna
  images?: { base64: string; mime: string }[] // up to 5 reference images
  image_base64?: string // legacy single-image compat
  image_mime?: string
  quality?: string // low | medium | high | xhigh | max — omitted means auto
  size?: string // auto | 1024x1024 | 1536x1024 | 1024x1536 | 2048x2048 | WIDTHxHEIGHT (multiples of 16)
  output_format?: string // png | jpeg | webp
  previous_response_id?: string // multi-turn editing: edit the previous result
  image_model?: string
  background?: string
  output_compression?: number
  action?: string
  complexity?: string
  moderation?: string
  request_id?: string
  role_hint?: string
}, signal?: AbortSignal): Promise<ImageStudioResult> {
  return request<ImageStudioResult>('/images/generate', {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  })
}

export function cancelImage(requestId: string, opts?: { keepalive?: boolean }) {
  return request<ImageCancelResult>('/images/cancel', {
    method: 'POST',
    body: JSON.stringify({ request_id: requestId }),
    keepalive: opts?.keepalive,
  })
}
