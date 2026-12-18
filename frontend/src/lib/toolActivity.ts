/**
 * Pure tool-activity reducer. No React. Imported by the store and by
 * node:test (explicit .ts suffix, type-only imports).
 */
import type { PlanHit, ToolActivityEvent, ToolKind, ToolRow, ToolStatus } from '../types/index.ts'
import { readNote } from './workNotes.ts'

const KINDS = new Set<ToolKind>([
  'file', 'search', 'repo', 'github', 'history', 'preview', 'web',
  'git', 'aws', 'mcp', 'edit', 'qa', 'step', 'local', 'process', 'plans',
  'browser_agent', 'app_capture', 'deploy_watch',
])
const PHASE_KINDS = new Set<ToolKind>(['step', 'edit', 'qa'])
const MAX_ROWS = 40
const OMITTED_ID = '__omitted__'

function clip(value: unknown, max: number): string {
  const text = typeof value === 'string' ? value : value == null ? '' : String(value)
  return text.length > max ? text.slice(0, max) : text
}

function asKind(value: unknown): ToolKind {
  return typeof value === 'string' && KINDS.has(value as ToolKind) ? value as ToolKind : 'step'
}

function asStatus(value: unknown, fallback: ToolStatus): ToolStatus {
  return value === 'running' || value === 'waiting' || value === 'done' || value === 'failed' || value === 'stopped'
    ? value
    : fallback
}

const PLAN_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const MAX_HITS = 5

/** Plan hits safe to render: uuid ids only, short text, no duplicates. */
export function cleanHits(raw: unknown): PlanHit[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const out: PlanHit[] = []
  for (const item of raw) {
    const record = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>
    const id = typeof record.id === 'string' ? record.id : ''
    if (!PLAN_ID.test(id) || out.some(hit => hit.id === id)) continue
    const title = clip(record.title, 160).replace(/\s+/g, ' ').trim() || 'Plan'
    const meta = clip(record.meta, 160).replace(/\s+/g, ' ').trim()
    out.push({ id, title, meta: meta || undefined })
    if (out.length >= MAX_HITS) break
  }
  return out.length ? out : undefined
}

const LINKED_PLAN = /#plan\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/gi

/**
 * Plans to show as Open plan cards under a reply: the newest lookup first, no
 * duplicates, and none the reply already links itself.
 */
export function planHitsFromRows(rows?: ToolRow[], replyText = ''): PlanHit[] {
  const linked = new Set<string>()
  for (const match of replyText.matchAll(LINKED_PLAN)) linked.add(match[1].toLowerCase())
  const seen = new Set<string>()
  const out: PlanHit[] = []
  for (const row of [...(rows || [])].reverse()) {
    if (row.status === 'failed' || row.status === 'stopped') continue
    for (const hit of row.plans || []) {
      const key = hit.id.toLowerCase()
      if (seen.has(key) || linked.has(key)) continue
      seen.add(key)
      out.push(hit)
    }
  }
  return out.slice(0, MAX_HITS)
}

export function capToolRows(rows: ToolRow[]): ToolRow[] {
  const real = rows.filter(r => r.id !== OMITTED_ID)
  if (real.length <= MAX_ROWS) return rows
  const head = real.slice(0, 5)
  // A plans row carries the Open plan cards, so a long run must not drop it.
  // Kept rows take slots from the tail so the total stays at MAX_ROWS.
  const kept = real.slice(5, real.length - 34).filter(r => r.plans?.length).slice(-MAX_HITS)
  const tail = real.slice(real.length - (34 - kept.length))
  const dropped = real.length - head.length - kept.length - tail.length
  const more: ToolRow = {
    id: OMITTED_ID,
    kind: 'step',
    label: `${dropped} more steps`,
    doneLabel: `${dropped} more steps`,
    status: 'done',
    startedAt: 0,
  }
  return [...head, more, ...kept, ...tail]
}

export function applyToolEvent(rows: ToolRow[], ev: ToolActivityEvent, now: number): ToolRow[] {
  if (!ev || typeof ev !== 'object') return rows
  const id = clip(ev.id, 80)
  if (!id) return rows
  const phase = ev.phase
  if (phase !== 'start' && phase !== 'update' && phase !== 'end') return rows

  if (phase === 'start') {
    if (rows.some(r => r.id === id)) return rows
    const label = clip(ev.label, 160) || 'Working'
    const row: ToolRow = {
      id,
      kind: asKind(ev.kind),
      label,
      doneLabel: clip(ev.done_label, 160) || label,
      target: clip(ev.target, 160) || undefined,
      status: 'running',
      startedAt: now,
      taskId: ev.task_id ? clip(ev.task_id, 80) : undefined,
      agent: ev.agent ? clip(ev.agent, 80) : undefined,
      ...readNote(ev.public_update, ev.in_reply),
    }
    return capToolRows([...rows, row])
  }

  const index = rows.findIndex(r => r.id === id)
  if (index < 0) return rows
  const current = rows[index]

  if (phase === 'update') {
    const status = ev.status === 'waiting' || ev.status === 'running' ? ev.status : current.status
    const target = ev.target != null && String(ev.target) !== '' ? clip(ev.target, 160) : current.target
    const taskId = current.taskId || (ev.task_id ? clip(ev.task_id, 80) : undefined)
    if (status === current.status && target === current.target && taskId === current.taskId) return rows
    const next = rows.slice()
    next[index] = { ...current, status, target, taskId }
    return next
  }

  let status: ToolStatus
  if (ev.status === 'stopped' || ev.summary === 'Stopped') status = 'stopped'
  else if (ev.ok === false) status = 'failed'
  else status = 'done'
  const ms = typeof ev.ms === 'number' && Number.isFinite(ev.ms) ? Math.max(0, ev.ms) : current.ms
  const next = rows.slice()
  next[index] = {
    ...current,
    status,
    endedAt: now,
    ms,
    summary: ev.summary != null ? clip(ev.summary, 160) : current.summary,
    preview: ev.preview != null ? clip(ev.preview, 400) : current.preview,
    taskId: current.taskId || (ev.task_id ? clip(ev.task_id, 80) : undefined),
    plans: ev.plans ? cleanHits(ev.plans) : current.plans,
  }
  return next
}

export function stopRunning(rows: ToolRow[], now: number): ToolRow[] {
  let changed = false
  const next = rows.map(row => {
    if (row.status !== 'running' && row.status !== 'waiting') return row
    changed = true
    const elapsed = row.startedAt > 0 ? Math.max(0, now - row.startedAt) : row.ms
    return { ...row, status: 'stopped' as const, endedAt: now, ms: elapsed }
  })
  return changed ? next : rows
}

export function finalizeTrail(rows: ToolRow[], now = Date.now()): ToolRow[] {
  return stopRunning(rows, now).map(row => ({
    id: row.id,
    kind: row.kind,
    label: row.label,
    doneLabel: row.doneLabel,
    target: row.target,
    status: row.status,
    startedAt: 0,
    ms: typeof row.ms === 'number' && Number.isFinite(row.ms) ? Math.max(0, row.ms) : undefined,
    summary: row.summary,
    preview: row.preview,
    taskId: row.taskId,
    plans: row.plans,
    ...readNote(row.publicUpdate, row.inReply),
  }))
}

export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return ''
  const safe = Math.max(0, ms)
  if (safe < 10000) {
    const seconds = safe / 1000
    return `${seconds.toFixed(1)}s`
  }
  if (safe < 60000) return `${Math.round(safe / 1000)}s`
  const minutes = Math.floor(safe / 60000)
  const seconds = Math.round((safe % 60000) / 1000)
  return `${minutes}m ${String(seconds).padStart(2, '0')}s`
}

function rowMs(row: ToolRow): number | null {
  if (typeof row.ms === 'number' && Number.isFinite(row.ms)) return Math.max(0, row.ms)
  if (typeof row.endedAt === 'number' && row.startedAt > 0) {
    const delta = row.endedAt - row.startedAt
    if (Number.isFinite(delta)) return Math.max(0, delta)
  }
  return null
}

export function turnWallMs(
  createdAt: string | undefined,
  rows: { startedAt?: number }[],
): number | undefined {
  const end = Date.parse(createdAt || '')
  const starts = rows.map(row => row.startedAt || 0).filter(n => n > 0)
  if (!Number.isFinite(end) || starts.length === 0) return undefined
  const wall = end - Math.min(...starts)
  return wall > 0 ? wall : undefined
}

export function summarizeTrail(rows: ToolRow[], wallMs?: number): string {
  const counted = rows.filter(row => row.id !== OMITTED_ID && !PHASE_KINDS.has(row.kind))
  let total = 0
  let known = false
  for (const row of rows) {
    if (row.id === OMITTED_ID) continue
    const ms = rowMs(row)
    if (ms == null) continue
    total += ms
    known = true
  }
  let wallStart = Infinity
  let wallEnd = 0
  let haveWall = false
  for (const row of rows) {
    if (row.id === OMITTED_ID) continue
    if (row.startedAt > 0 && typeof row.endedAt === 'number' && row.endedAt >= row.startedAt) {
      wallStart = Math.min(wallStart, row.startedAt)
      wallEnd = Math.max(wallEnd, row.endedAt)
      haveWall = true
    }
  }
  const span = haveWall ? wallEnd - wallStart : (known ? total : 0)
  const shown = wallMs && wallMs > span ? wallMs : span
  const duration = shown >= 100 ? formatDuration(shown) : ''
  if (counted.length === 0) return duration ? `Finished in ${duration}` : 'Finished'
  const noun = counted.length === 1 ? 'tool' : 'tools'
  return duration ? `Used ${counted.length} ${noun} · ${duration}` : `Used ${counted.length} ${noun}`
}

const EMOJI = /^(?:\p{Extended_Pictographic}|\p{Emoji_Presentation}|[\u2600-\u27BF])+\s*/u

export function stripLeadingEmoji(text: string): string {
  return text.replace(EMOJI, '').trim()
}

export function deriveStage(input: {
  rows: ToolRow[]
  content?: string
  progress?: string
  isThinking?: boolean
  isBuildingEdit?: boolean
  writingLive?: boolean
}): { label: string; tone: 'work' | 'wait' | 'write' | 'think' } {
  if (input.rows.some(row => row.status === 'waiting')) {
    return { label: 'Waiting for your approval', tone: 'wait' }
  }
  const running = [...input.rows].reverse().find(row => row.status === 'running')
  if (running) {
    const label = running.target ? `${running.label} · ${running.target}` : running.label
    return { label, tone: 'work' }
  }
  if (input.isBuildingEdit || input.writingLive) return { label: 'Writing the change', tone: 'write' }
  if ((input.content || '').trim()) return { label: 'Writing the reply', tone: 'write' }
  if (input.isThinking) return { label: 'Thinking', tone: 'think' }
  const progress = stripLeadingEmoji((input.progress || '').trim())
  if (progress && progress !== 'Thinking...' && progress !== 'Thinking') {
    return { label: progress, tone: 'think' }
  }
  return { label: 'Thinking', tone: 'think' }
}

export function modelFamily(id?: string): { name: string; family: 'claude' | 'gpt' | 'grok' | 'gemini' | 'local' | 'unknown' } {
  const model = (id || '').toLowerCase()
  if (model.startsWith('claude')) return { name: 'Claude', family: 'claude' }
  if (model.startsWith('gpt') || /^o\d/.test(model)) return { name: 'GPT', family: 'gpt' }
  if (model.startsWith('grok')) return { name: 'Grok', family: 'grok' }
  if (model.startsWith('gemini')) return { name: 'Gemini', family: 'gemini' }
  if (model.startsWith('ollama')) return { name: 'Local', family: 'local' }
  return { name: 'SurgicalAI', family: 'unknown' }
}

export function hydrateToolRows(raw: unknown): ToolRow[] {
  if (!Array.isArray(raw)) return []
  const rows: ToolRow[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const id = clip(record.id, 80)
    if (!id) continue
    const label = clip(record.label, 160) || 'Working'
    const ms = typeof record.ms === 'number' && Number.isFinite(record.ms) ? Math.max(0, record.ms) : undefined
    rows.push({
      id,
      kind: asKind(record.kind),
      label,
      doneLabel: clip(record.doneLabel ?? record.done_label, 160) || label,
      target: record.target ? clip(record.target, 160) : undefined,
      status: asStatus(record.status, 'done'),
      startedAt: typeof record.startedAt === 'number' && Number.isFinite(record.startedAt) ? record.startedAt : 0,
      ms,
      summary: record.summary ? clip(record.summary, 160) : undefined,
      preview: record.preview ? clip(record.preview, 400) : undefined,
      taskId: record.taskId || record.task_id ? clip(record.taskId || record.task_id, 80) : undefined,
      agent: record.agent ? clip(record.agent, 80) : undefined,
      plans: cleanHits(record.plans),
      ...readNote(record.publicUpdate ?? record.public_update, record.inReply ?? record.in_reply),
    })
  }
  return rows
}
