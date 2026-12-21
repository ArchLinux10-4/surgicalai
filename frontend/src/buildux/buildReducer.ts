/**
 * Pure build-run state. Stream start/end is separate from terminal signals:
 * an agent run stays open when the planning stream ends, and abort does not
 * depend on a `done` chunk.
 */
import type { TapEndReason, TapMeta } from './streamTap.ts'
import { buildTitle } from './title.ts'
import { buildCoverage } from '../lib/buildCoverage.ts'
import { buildPauseNotice } from '../lib/buildPause.ts'
import { countHunkRows, hunkFromEvent, liveCardToHunks } from './hunks.ts'
import {
  isTerminalStatus,
  type BuildCard,
  type BuildRun,
  type BuildStep,
  type RunKind,
  type RunStatus,
  type StepCursor,
  type StepStatus,
} from './types.ts'

type Chunk = Record<string, any>

export interface RunEvent {
  type: 'start' | 'chunk' | 'end' | 'dismiss'
  sessionId: string
  now: number
  meta?: TapMeta
  streamSeq?: number
  chunk?: Chunk
  reason?: TapEndReason
  planTitle?: string
}

const PHASES: Array<{ id: string; label: string }> = [
  { id: 'phase:analyze', label: 'Reading the code' },
  { id: 'phase:code', label: 'Writing the change' },
  { id: 'phase:qa', label: 'Checking the change' },
]

function blank(sessionId: string, kind: RunKind, title: string, now: number): BuildRun {
  return {
    sessionId,
    kind,
    title,
    status: 'pending',
    visible: false,
    startedAt: now,
    endedAt: null,
    steps: [],
    cards: [],
    detail: '',
    thinking: false,
    error: '',
    serverRun: false,
    settledStreams: [],
    openStreams: [],
    accepted: [],
    hasTaskPlan: false,
    hasBuildSteps: false,
    phase: null,
    planTitles: {},
    streamTask: {},
    added: 0,
    removed: 0,
    files: [],
  }
}

function copy(run: BuildRun): BuildRun {
  return {
    ...run,
    steps: run.steps.map((step) => ({ ...step })),
    cards: run.cards.map((card) => ({ ...card, live: card.live ? { ...card.live } : undefined, hunks: card.hunks })),
    settledStreams: run.settledStreams.slice(),
    openStreams: run.openStreams.slice(),
    accepted: run.accepted.slice(),
    planTitles: { ...run.planTitles },
    streamTask: { ...run.streamTask },
    files: run.files.slice(),
  }
}

function titleKey(filename: string, symbol: string): string {
  return `${filename}\n${symbol}`
}

function stepLabel(run: BuildRun, filename: string, symbol: string, kind: 'edit' | 'create', merged: number): string {
  const titled = run.planTitles[titleKey(filename, symbol)]
  const base = titled || (kind === 'create' ? `Create ${filename}` : (symbol ? `Edit ${symbol}` : `Edit ${filename}`))
  return merged > 1 ? `${base} +${merged} merged` : base
}

function relabel(run: BuildRun) {
  for (const step of run.steps) {
    if (step.kind === 'edit' || step.kind === 'create') {
      step.label = stepLabel(run, step.filename, step.symbol, step.kind, step.merged)
    }
  }
}

function reveal(run: BuildRun) {
  run.visible = true
  if (run.status === 'pending') run.status = 'working'
}

function rememberFile(run: BuildRun, filename: string) {
  if (filename && !run.files.includes(filename)) run.files.push(filename)
}

function stripDetail(text: string): string {
  return String(text || '').replace(/^[^\p{L}\p{N}"'(]+/u, '').trim()
}

function finishSteps(run: BuildRun, hint: 'done' | 'partial' | 'failed' | 'stopped'): BuildStep[] {
  const phaseOnly = run.kind === 'edit' && !run.hasBuildSteps && run.steps.every((step) => step.kind === 'phase')
  if (phaseOnly && (hint === 'done' || hint === 'partial')) {
    return run.steps.map((step) => ({ ...step, status: 'done' as const }))
  }
  return run.steps.map((step) => {
    if (step.status === 'pending') return { ...step, status: 'skipped' as const }
    if (step.status === 'running' && hint === 'partial' && run.kind === 'plan') {
      return { ...step, status: 'skipped' as const }
    }
    if (step.status === 'running' && (hint === 'failed' || hint === 'stopped')) {
      return { ...step, status: (hint === 'failed' ? 'blocked' : 'skipped') as StepStatus }
    }
    if (step.status === 'running' && (hint === 'done' || hint === 'partial')) {
      return { ...step, status: 'done' as const }
    }
    return step
  })
}

function finalize(run: BuildRun, hint: 'done' | 'partial' | 'failed' | 'stopped', now: number) {
  if (isTerminalStatus(run.status)) return
  const steps = finishSteps(run, hint)
  let status: RunStatus
  if (hint === 'stopped') status = 'stopped'
  else if (hint === 'failed') status = 'failed'
  else if (steps.some((step) => step.status === 'blocked' || step.status === 'skipped')) status = 'partial'
  else status = hint === 'partial' ? 'partial' : 'done'
  run.steps = steps
  run.status = status
  run.endedAt = now
  run.fileProgress = undefined
  run.thinking = false
  run.openStreams = []
}

function ensurePhaseSteps(run: BuildRun) {
  if (run.hasBuildSteps || run.kind !== 'edit') return
  if (run.steps.some((step) => step.kind !== 'phase')) return
  if (run.steps.length > 0) return
  run.steps = PHASES.map((phase) => ({
    id: phase.id,
    label: phase.label,
    filename: '',
    symbol: '',
    status: 'pending' as const,
    kind: 'phase' as const,
    merged: 1,
  }))
}

function applyPhase(run: BuildRun, phase: string) {
  run.phase = phase
  if (phase === 'code') reveal(run)
  ensurePhaseSteps(run)
  if (run.hasBuildSteps) return
  const order = ['analyze', 'code', 'qa']
  if (phase === 'done') {
    run.steps = run.steps.map((step) => step.kind === 'phase' ? { ...step, status: 'done' as const } : step)
    return
  }
  const index = order.indexOf(phase)
  if (index < 0) return
  run.steps = run.steps.map((step, stepIndex) => {
    if (step.kind !== 'phase') return step
    if (stepIndex < index) return { ...step, status: 'done' as const }
    if (stepIndex === index) return { ...step, status: 'running' as const }
    return step
  })
}

function applyEditLive(run: BuildRun, chunk: Chunk, streamSeq: number) {
  const rawId = String(chunk.id || '')
  if (!rawId) return
  const id = `${streamSeq}:${rawId}`
  const op = String(chunk.op || '')
  const existing = run.cards.find((card) => card.id === id)
  if (op !== 'open' && !existing) return
  const planStep = chunk.step != null ? String(chunk.step) : null
  const stepId = run.streamTask[streamSeq] || planStep
  if (op === 'open') {
    reveal(run)
    run.cards.push({
      id,
      streamSeq,
      stepId,
      planStep,
      filename: String(chunk.filename || 'file'),
      symbol: String(chunk.symbol || ''),
      kind: chunk.kind === 'new_file' ? 'new_file' : 'edit',
      status: 'writing',
      hunks: [],
      added: 0,
      removed: 0,
      truncated: false,
      live: {
        mode: String(chunk.mode || 'unresolved'),
        original: chunk.original ?? null,
        oldCode: '',
        newCode: '',
        startLine: typeof chunk.start_line === 'number' ? chunk.start_line : null,
        endLine: typeof chunk.end_line === 'number' ? chunk.end_line : null,
        rawId,
      },
    })
    return
  }
  if (!existing?.live) return
  if (chunk.symbol) existing.symbol = String(chunk.symbol)
  if (op === 'delta') {
    const text = String(chunk.text || '')
    if (chunk.field === 'old_code') existing.live.oldCode += text
    else existing.live.newCode += text
    return
  }
  if (op === 'close') {
    if (existing.status !== 'dropped') existing.status = 'done'
    if (chunk.mode) existing.live.mode = String(chunk.mode)
    if ('original' in chunk) existing.live.original = chunk.original ?? null
    if (chunk.filename) existing.filename = String(chunk.filename)
    if (typeof chunk.start_line === 'number') existing.live.startLine = chunk.start_line
    if (typeof chunk.end_line === 'number') existing.live.endLine = chunk.end_line
    const hunks = liveCardToHunks({
      mode: existing.live.mode,
      status: 'done',
      original: existing.live.original,
      oldCode: existing.live.oldCode,
      newCode: existing.live.newCode,
      startLine: existing.live.startLine,
    })
    const counts = countHunkRows(hunks)
    existing.hunks = hunks
    existing.added = counts.added
    existing.removed = counts.removed
    run.added += counts.added
    run.removed += counts.removed
    rememberFile(run, existing.filename)
    return
  }
  if (op === 'discard') existing.status = 'dropped'
}

function applyBuildEdit(run: BuildRun, chunk: Chunk, streamSeq: number) {
  reveal(run)
  const stepId = chunk.task_id != null && String(chunk.task_id) !== ''
    ? String(chunk.task_id)
    : (chunk.step != null ? String(chunk.step) : null)
  const planStep = chunk.step != null ? String(chunk.step) : null
  const hunks = Array.isArray(chunk.hunks) ? chunk.hunks : []
  const baseId = String(chunk.id || `b${chunk.step ?? 'x'}`)
  const fresh: BuildCard[] = hunks.map((hunk: Chunk, index: number) => {
    const built = hunkFromEvent(hunk)
    const counts = countHunkRows([built])
    return {
      id: `${streamSeq}:${baseId}:${index}`,
      streamSeq,
      stepId,
      planStep,
      filename: String(chunk.filename || 'file'),
      symbol: String(chunk.symbol || ''),
      kind: chunk.kind === 'new_file' ? 'new_file' : 'edit',
      status: 'done' as const,
      hunks: [built],
      added: counts.added,
      removed: counts.removed,
      truncated: Boolean(chunk.truncated),
    }
  })
  let at = -1
  if (planStep !== null && fresh.length > 0) {
    for (let i = run.cards.length - 1; i >= 0; i--) {
      const card = run.cards[i]
      if (card.live && card.streamSeq === streamSeq && card.planStep === planStep) {
        run.added -= card.added
        run.removed -= card.removed
        run.cards.splice(i, 1)
        at = i
      }
    }
  }
  if (at >= 0) run.cards.splice(at, 0, ...fresh)
  else run.cards.push(...fresh)
  run.added += Number(chunk.added || 0)
  run.removed += Number(chunk.removed || 0)
  rememberFile(run, String(chunk.filename || ''))
}

function upsertExecutionStep(run: BuildRun, id: string, filename: string, symbol: string, status: StepStatus, reason?: string) {
  let step = run.steps.find((item) => item.id === id)
  if (!step) {
    step = {
      id,
      filename,
      symbol,
      status,
      kind: 'edit',
      merged: 1,
      label: stepLabel(run, filename, symbol, 'edit', 1),
      reason,
    }
    run.steps.push(step)
    return
  }
  step.status = status
  if (filename) step.filename = filename
  if (symbol) step.symbol = symbol
  if (reason) step.reason = reason
  step.label = stepLabel(run, step.filename, step.symbol, step.kind === 'create' ? 'create' : 'edit', step.merged)
}

function taskStatus(status: string): StepStatus {
  if (status === 'running') return 'running'
  if (status === 'done' || status === 'skipped') return 'done'
  if (status === 'blocked' || status === 'cancelled' || status === 'error') return 'blocked'
  return 'pending'
}

function applyChunk(run: BuildRun, chunk: Chunk, streamSeq: number, now: number) {
  const type = String(chunk.type || '')
  if (type === 'progress' || type === 'task_progress') {
    const detail = stripDetail(String(chunk.content || ''))
    if (type === 'progress' && chunk.build_file === true && detail && !isTerminalStatus(run.status)) {
      reveal(run)
      run.fileProgress = detail
      return
    }
    if (detail) run.detail = detail
    return
  }
  if (type === 'thinking_start' || type === 'thinking' || type === 'task_thinking') {
    run.thinking = true
    return
  }
  if (type === 'thinking_end') {
    run.thinking = false
    return
  }
  if (type === 'phase') {
    applyPhase(run, String(chunk.phase || ''))
    return
  }
  if (type === 'edit_start') {
    reveal(run)
    return
  }
  if (type === 'edit_live') {
    applyEditLive(run, chunk, streamSeq)
    return
  }
  if (type === 'build_steps') {
    reveal(run)
    run.hasBuildSteps = true
    const list = Array.isArray(chunk.steps) ? chunk.steps : []
    run.steps = list.map((step: Chunk) => {
      const filename = String(step.filename || '')
      const symbol = String(step.symbol || '')
      const merged = Number(step.merged || 1)
      return {
        id: String(step.id),
        filename,
        symbol,
        merged,
        status: 'pending' as const,
        kind: 'edit' as const,
        label: stepLabel(run, filename, symbol, 'edit', merged),
      }
    })
    return
  }
  if (type === 'build_step') {
    reveal(run)
    const id = String(chunk.id)
    const status: StepStatus = chunk.status === 'done' ? 'done' : chunk.status === 'blocked' ? 'blocked' : 'running'
    let step = run.steps.find((item) => item.id === id)
    if (!step) {
      step = {
        id,
        filename: '',
        symbol: '',
        status,
        kind: chunk.kind === 'create' ? 'create' : 'edit',
        merged: 1,
        label: '',
      }
      run.steps.push(step)
    }
    step.status = status
    if (chunk.kind === 'create' || chunk.kind === 'edit') step.kind = chunk.kind
    if (chunk.reason) step.reason = String(chunk.reason)
    step.label = stepLabel(run, step.filename, step.symbol, step.kind === 'create' ? 'create' : 'edit', step.merged)
    return
  }
  if (type === 'build_edit') {
    applyBuildEdit(run, chunk, streamSeq)
    return
  }
  if (type === 'plan_updated') {
    const tasks = Array.isArray(chunk.tasks) ? chunk.tasks : []
    for (const task of tasks) {
      const filename = String(task?.filename || '')
      const symbol = String(task?.symbol || '')
      const title = String(task?.title || '')
      if (filename && symbol && title) run.planTitles[titleKey(filename, symbol)] = title
    }
    if (typeof chunk.title === 'string' && chunk.title) run.title = chunk.title
    relabel(run)
    return
  }
  if (type === 'plan_step') {
    if (chunk.status === 'running') reveal(run)
    if (run.hasBuildSteps || !chunk.task_id) return
    const status: StepStatus = chunk.status === 'done' ? 'done' : chunk.status === 'blocked' ? 'blocked' : chunk.status === 'running' ? 'running' : 'pending'
    upsertExecutionStep(run, String(chunk.task_id), String(chunk.filename || ''), String(chunk.symbol || ''), status, chunk.reason ? String(chunk.reason) : undefined)
    return
  }
  if (type === 'build_segment') {
    // IDs are local to a file attempt. Retire its previews, not the run:
    // the next file's progress arrives BEFORE this boundary.
    run.cards = []
    run.steps = []
    run.hasBuildSteps = false
    run.thinking = false
    run.settledStreams = run.settledStreams.filter(seq => seq !== streamSeq)
    run.detail = 'Preparing the next file attempt'
    return
  }
  if (type === 'build_paused') {
    reveal(run)
    const notice = buildPauseNotice(chunk)
    if (notice.runError) run.error = notice.runError
    else run.detail = notice.toastBody
    return
  }
  if (type === 'plan_coverage') {
    // A completed stream can contain rejected proposals, including from
    // earlier segments no longer present in this segment's execution list.
    const { complete, held: pending, message } = buildCoverage(chunk)
    if (!complete) {
      run.detail = message
      for (const step of run.steps) {
        const held = pending.find(item => item.filename === step.filename && item.symbol === step.symbol)
        if (held) {
          step.status = 'blocked'
          step.reason = held.reason || 'Not verified'
        }
      }
    }
    finalize(run, complete ? 'done' : 'partial', now)
    return
  }
  if (type === 'plan_failed') {
    reveal(run)
    run.error = String(chunk.reason || chunk.content || 'Plan failed')
    finalize(run, 'failed', now)
    return
  }
  if (type === 'task_plan') {
    reveal(run)
    run.hasTaskPlan = true
    run.serverRun = Boolean(chunk.server_run)
    const tasks = Array.isArray(chunk.tasks) ? chunk.tasks : []
    run.steps = tasks.map((task: Chunk, index: number) => ({
      id: String(task.id ?? index),
      label: String(task.title || `Step ${index + 1}`),
      filename: '',
      symbol: '',
      status: taskStatus(String(task.status || 'pending')),
      kind: 'task' as const,
      merged: 1,
    }))
    return
  }
  if (type === 'task_start' || type === 'task_done' || type === 'task_skipped' || type === 'task_blocked' || type === 'task_cancelled') {
    reveal(run)
    const id = String(chunk.id || '')
    if (!id) return
    const status = type === 'task_start' ? 'running' : type === 'task_done' || type === 'task_skipped' ? 'done' : 'blocked'
    let step = run.steps.find((item) => item.id === id)
    if (!step) {
      run.steps.push({
        id,
        label: String(chunk.title || 'Task'),
        filename: '',
        symbol: '',
        status,
        kind: 'task',
        merged: 1,
      })
      return
    }
    step.status = status
    if (chunk.reason) step.reason = String(chunk.reason)
    return
  }
  if (type === 'tasks_complete') {
    const status = String(chunk.status || 'done')
    if (status === 'blocked') finalize(run, 'failed', now)
    else if (status === 'cancelled') finalize(run, 'stopped', now)
    else if (status === 'credit_paused') finalize(run, 'partial', now)
    else finalize(run, 'done', now)
    return
  }
  if (type === 'smart_result') {
    if (!run.settledStreams.includes(streamSeq)) run.settledStreams.push(streamSeq)
    return
  }
  if (type === 'error') {
    run.error = String(chunk.content || 'Build failed')
    if (run.visible) finalize(run, 'failed', now)
    else run.status = 'failed'
    return
  }
  if (type === 'done') {
    run.thinking = false
    run.fileProgress = undefined
  }
}

function onStart(prev: BuildRun | null, event: RunEvent): BuildRun | null {
  const meta = event.meta
  if (!meta) return prev
  const seq = event.streamSeq ?? 0
  if (meta.kind === 'smart') {
    if (meta.mode === 'ask' || meta.mode === 'plan') return prev
    const kind: RunKind = meta.mode === 'agent' ? 'agent' : 'edit'
    const run = blank(event.sessionId, kind, buildTitle(meta.message) || (kind === 'agent' ? 'Agent' : 'Build'), event.now)
    run.openStreams = [seq]
    run.accepted = [seq]
    return run
  }
  if (meta.kind === 'task') {
    if (prev && prev.kind === 'agent' && !isTerminalStatus(prev.status)) {
      const run = copy(prev)
      if (!run.openStreams.includes(seq)) run.openStreams.push(seq)
      if (!run.accepted.includes(seq)) run.accepted.push(seq)
      if (meta.taskId) run.streamTask[seq] = String(meta.taskId)
      return run
    }
    const run = blank(event.sessionId, 'agent', 'Agent', event.now)
    run.openStreams = [seq]
    run.accepted = [seq]
    if (meta.taskId) run.streamTask[seq] = String(meta.taskId)
    return run
  }
  const run = blank(event.sessionId, 'plan', event.planTitle || 'Plan', event.now)
  run.openStreams = [seq]
  run.accepted = [seq]
  return run
}

function onEnd(run: BuildRun, reason: TapEndReason, streamSeq: number, now: number) {
  run.openStreams = run.openStreams.filter((seq) => seq !== streamSeq)
  if (reason === 'aborted') {
    if (!isTerminalStatus(run.status)) finalize(run, 'stopped', now)
    return
  }
  if (isTerminalStatus(run.status)) return
  if (run.kind === 'agent') {
    if (!run.hasTaskPlan && run.openStreams.length === 0) finalize(run, reason === 'error' ? 'failed' : 'done', now)
    return
  }
  // Closing a plan segment is not evidence that all steps shipped.
  if (run.openStreams.length === 0) finalize(run, reason === 'error' ? 'failed' : run.kind === 'plan' ? 'partial' : 'done', now)
}

export function reduceOne(prev: BuildRun | null, event: RunEvent): BuildRun | null {
  if (event.type === 'dismiss') return null
  if (event.type === 'start') return onStart(prev, event)
  if (!prev) return prev
  if (event.type === 'end' && !prev.openStreams.includes(event.streamSeq ?? 0)) return prev
  if (event.type === 'chunk' && prev.accepted.length > 0 && !prev.accepted.includes(event.streamSeq ?? 0)) {
    return prev
  }
  const run = copy(prev)
  if (event.type === 'chunk') applyChunk(run, event.chunk || {}, event.streamSeq ?? 0, event.now)
  else if (event.type === 'end') onEnd(run, event.reason || 'done', event.streamSeq ?? 0, event.now)
  return run
}

export function reduceRuns(runs: Record<string, BuildRun | null>, event: RunEvent): Record<string, BuildRun | null> {
  const prev = runs[event.sessionId] ?? null
  const next = reduceOne(prev, event)
  if (next === prev) return runs
  return { ...runs, [event.sessionId]: next }
}

export function stepCursor(run: BuildRun): StepCursor {
  const steps = run.steps
  const total = steps.length
  if (total === 0) return { n: 0, total: 0, label: run.detail || 'Working' }
  if (isTerminalStatus(run.status)) return { n: total, total, label: steps[total - 1].label }
  const running = steps.findIndex((step) => step.status === 'running')
  if (running >= 0) return { n: running + 1, total, label: steps[running].label }
  const doneCount = steps.filter((step) => step.status === 'done').length
  const n = Math.min(doneCount + 1, total)
  return { n, total, label: steps[Math.max(0, n - 1)].label }
}

export function cardsVisible(run: BuildRun, card: BuildCard): boolean {
  if (run.serverRun) return false
  if (isTerminalStatus(run.status)) return false
  if (run.settledStreams.includes(card.streamSeq)) return false
  if (card.status === 'dropped') return false
  return true
}

export interface ServerTask {
  id: string
  title?: string
  status?: string
  detail?: string
  progress?: string
}

export function withServerTasks(run: BuildRun, tasks: ServerTask[] | null | undefined): BuildRun {
  if (!run.serverRun) return run
  if (!tasks || tasks.length === 0) return { ...run, visible: true }
  const steps: BuildStep[] = tasks.map((task, index) => ({
    id: String(task.id ?? index),
    label: String(task.title || `Step ${index + 1}`),
    filename: '',
    symbol: '',
    status: taskStatus(String(task.status || 'pending')),
    kind: 'task',
    merged: 1,
  }))
  const terminal = new Set(['done', 'blocked', 'cancelled', 'error'])
  const allTerminal = tasks.every((task) => terminal.has(String(task.status)))
  let status = run.status
  if (allTerminal) {
    const anyBad = tasks.some((task) => task.status !== 'done')
    const anyDone = tasks.some((task) => task.status === 'done')
    status = !anyBad ? 'done' : anyDone ? 'partial' : 'failed'
  } else if (!isTerminalStatus(run.status)) {
    status = 'working'
  }
  const running = tasks.find((task) => task.status === 'running')
  return {
    ...run,
    steps,
    status,
    visible: true,
    cards: [],
    detail: stripDetail(String(running?.progress || running?.detail || run.detail || '')),
  }
}
