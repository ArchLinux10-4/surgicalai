import type { PlanTask, PlanPhase } from '../types/index.ts'
import { stripInternalTags } from './prepareAssistantMarkdown.ts'

export type RowState = 'pending' | 'running' | 'done' | 'blocked'
export type ActionKind = 'build' | 'retry' | 'stop' | 'built' | 'none'

export function planBody(markdown: string): string {
  return stripInternalTags(markdown || '').trim()
}

/** Body under the document title. Drops a leading heading that repeats the title. */
export function planDocumentBody(markdown: string, title: string): string {
  const body = planBody(markdown)
  const match = body.match(/^#\s+([^\n]+)\n*/)
  if (!match) return body
  const heading = match[1].replace(/\s+#+\s*$/, '').trim()
  const wanted = (title || '').trim()
  if (!wanted || heading.toLowerCase() !== wanted.toLowerCase()) return body
  return body.slice(match[0].length).trim()
}

function normalizeText(text: string): string {
  return (text || '').replace(/\s+/g, ' ').trim()
}

function proseLinesOutsideFences(text: string): string[] {
  const lines = text.split('\n')
  const out: string[] = []
  let inFence = false
  for (const line of lines) {
    const t = line.trim()
    if (/^```/.test(t)) {
      inFence = !inFence
      continue
    }
    if (inFence) continue
    out.push(line)
  }
  return out
}

export function planOverview(markdown: string, max = 280): string {
  const body = planBody(markdown)
  if (!body) return ''
  const blocks = proseLinesOutsideFences(body).join('\n').split(/\n\s*\n/)
  for (const block of blocks) {
    const line = block.split('\n').find((l) => {
      const s = l.trim()
      if (!s) return false
      if (/^#{1,6}\s/.test(s)) return false
      if (/^[-*+]\s/.test(s)) return false
      if (/^>\s/.test(s)) return false
      if (/^\|/.test(s)) return false
      if (/^\d+\.\s/.test(s)) return false
      return true
    })
    if (!line) continue
    const plain = line
      .trim()
      .replace(/\*\*([^*]+)\*\*/g, '$1')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    if (plain) {
      if (plain.length <= max) return plain
      return `${plain.slice(0, max - 1)}…`
    }
  }
  return ''
}

export function rowState(t: PlanTask, phase: PlanPhase): RowState {
  if (t.status === 'done') return 'done'
  if (t.status === 'running') return 'running'
  if (t.status === 'blocked' || t.status === 'error') return 'blocked'
  if (t.status === 'pending' && (t.result_summary || '').trim() && phase !== 'implementing') {
    return 'blocked'
  }
  return 'pending'
}

export function rowText(t: PlanTask): string {
  return (t.detail || '').trim() || t.title || ''
}

export function rowNote(t: PlanTask, state: RowState): string {
  if (state !== 'blocked') return ''
  return (t.result_summary || '').trim() || 'This step was not produced.'
}

function needsWorkCount(tasks: PlanTask[]): number {
  return tasks.filter(
    (t) =>
      t.status === 'blocked' ||
      t.status === 'error' ||
      (t.status === 'pending' && (t.result_summary || '').trim()),
  ).length
}

export function planAction(
  phase: PlanPhase,
  tasks: PlanTask[],
  busy: boolean,
): { kind: ActionKind; label: string; disabled: boolean } {
  if (phase === 'complete' && tasks.length > 0 && tasks.every((t) => t.status === 'done')) {
    return { kind: 'built', label: 'Built', disabled: true }
  }
  if (phase === 'implementing') {
    return { kind: 'stop', label: 'Stop', disabled: false }
  }
  if (phase === 'ready' || phase === 'blocked') {
    const actionable = tasks.some((t) => t.status === 'pending' || t.status === 'blocked')
    if (actionable) {
      const retry = tasks.some((t) => t.status === 'done')
      return {
        kind: retry ? 'retry' : 'build',
        label: retry ? 'Retry remaining' : 'Build',
        disabled: busy,
      }
    }
  }
  return { kind: 'none', label: '', disabled: false }
}

export function todoSummary(phase: PlanPhase, tasks: PlanTask[]): string {
  const total = tasks.length
  const done = tasks.filter((t) => t.status === 'done').length
  const delivered = tasks.filter((t) => t.delivered).length
  const meter = phase === 'implementing' ? delivered || done : done
  if (phase === 'complete') return done === total && total > 0 ? 'All done' : `${done} of ${total} done`
  if (phase === 'implementing') return `Building ${meter} of ${total}`
  const open = needsWorkCount(tasks)
  if (open > 0) return `${open} need work`
  if (total > 0) return `${total} to-do${total === 1 ? '' : 's'}`
  return ''
}

export type PlanTabBadgeKind = 'none' | 'ready' | 'building' | 'attention' | 'done'

export function planTabBadge(
  phase: PlanPhase,
  tasks: PlanTask[],
): { kind: PlanTabBadgeKind; count: number } {
  if (phase === 'implementing') {
    return {
      kind: 'building',
      count: tasks.filter((t) => t.status !== 'done').length,
    }
  }
  if (phase === 'complete') {
    const count = tasks.filter(t => t.status !== 'done').length
    return count || !tasks.length ? { kind: 'attention', count } : { kind: 'done', count: 0 }
  }
  const open = tasks.filter(
    (t) => t.status === 'pending' || t.status === 'blocked' || t.status === 'error',
  ).length
  if (phase === 'blocked') return { kind: 'attention', count: open }
  if (phase === 'ready' && open > 0) return { kind: 'ready', count: open }
  return { kind: 'none', count: 0 }
}

export function isPlanReply(messageContent: string, planMarkdown: string): boolean {
  const a = normalizeText(stripInternalTags(messageContent || ''))
  const b = normalizeText(stripInternalTags(planMarkdown || ''))
  if (!a || !b) return false
  return a === b
}