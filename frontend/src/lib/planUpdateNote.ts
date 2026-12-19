/**
 * What a Plan turn did to the plan, in words the user can read.
 *
 * The server builds one record per turn (backend/services/plan_artifact.py
 * `plan_update_note`). It rides on the live `plan_*` event as `note` and is
 * saved on the message as `_plan_update`, so the chat shows the same line
 * live and after a reload. This file only reads that record.
 */

export type PlanUpdateKind = 'created' | 'updated' | 'unchanged' | 'kept' | 'locked' | 'missing'

export interface PlanChangeItem {
  label: string
  filename?: string
  symbol?: string
  before?: string
  after?: string
}

export interface PlanChange {
  previous_version?: number | null
  version?: number | null
  steps_before?: number
  steps_after?: number
  added?: PlanChangeItem[]
  removed?: PlanChangeItem[]
  changed?: PlanChangeItem[]
  reordered?: boolean
  doc_added?: number
  doc_removed?: number
  title_changed?: boolean
  previous_title?: string
  same?: boolean
  summary?: string
}

export interface PlanUpdateNote {
  lookup_end?: 'rounds' | 'time' | 'incomplete'
  kind: PlanUpdateKind
  version?: number | null
  title?: string
  plan_id?: string | null
  run_id?: string | null
  verified?: boolean
  reason?: string
  text?: string
  change?: PlanChange | null
}

export type PlanStage = 'reviewing' | 'updating' | 'saving'

export interface PlanStatus {
  stage: PlanStage
  version?: number | null
}

const KINDS = new Set(['created', 'updated', 'unchanged', 'kept', 'locked', 'missing'])

export function asPlanUpdateNote(value: unknown): PlanUpdateNote | null {
  if (!value || typeof value !== 'object') return null
  const v = value as any
  if (!KINDS.has(v.kind)) return null
  return v as PlanUpdateNote
}

/** Older plan_missing events have no server note. */
export function noteFromPlanEvent(event: any): PlanUpdateNote | null {
  if (!event || typeof event !== 'object') return null
  if (event.type === 'plan_missing') {
    const server = asPlanUpdateNote(event.note)
    if (server?.kind === 'missing') return server
    return { kind: 'missing', text: 'The model did not return a plan, so nothing was saved.' }
  }
  return asPlanUpdateNote(event.note)
}

export function asPlanStatus(event: any): PlanStatus | null {
  const stage = event?.stage
  if (stage !== 'reviewing' && stage !== 'updating' && stage !== 'saving') return null
  const v = Number(event.version)
  return { stage, version: Number.isFinite(v) ? v : null }
}

export function statusLabel(status: PlanStatus | null | undefined): string {
  if (!status) return ''
  if (status.stage === 'reviewing') return 'Reviewing the plan'
  if (status.stage === 'updating') return 'Updating the plan'
  return 'Saving the plan'
}

export function isSuccessKind(kind: PlanUpdateKind): boolean {
  return kind === 'created' || kind === 'updated' || kind === 'unchanged'
}

/** Kinds where the reply text is the plan itself, so the chat shows the card instead. */
export function replacesReplyText(kind: PlanUpdateKind): boolean {
  return isSuccessKind(kind)
}

export function noteHeadline(note: PlanUpdateNote): string {
  const v = note.version ? ` · v${note.version}` : ''
  switch (note.kind) {
    case 'created': return `Plan created${v}`
    case 'updated': return `Plan updated${v}`
    case 'unchanged': return note.lookup_end ? 'Plan unchanged' : 'No changes needed'
    case 'kept': return 'Plan not updated'
    case 'locked': return 'Plan is locked'
    case 'missing': return 'No plan saved'
  }
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

/** One calm line under the headline. */
export function noteDetail(note: PlanUpdateNote): string {
  if (note.lookup_end && isSuccessKind(note.kind)) {
    return 'Research reached its limit. Review the assumptions and unverified steps before building.'
  }
  const c = note.change
  if (note.kind === 'created') {
    const n = c?.steps_after ?? 0
    return n > 0 ? `${plural(n, 'step')} saved to the Plan tab.` : 'Saved to the Plan tab.'
  }
  if (note.kind === 'updated') {
    const from = c?.previous_version
    const lead = from ? `From v${from}. ` : ''
    return `${lead}${(c?.summary || 'Saved to the Plan tab.')}`.trim()
  }
  if (note.kind === 'unchanged') {
    return 'The plan already matches this request, so nothing was rewritten.'
  }
  return (note.text || '').trim()
}

export interface ChangeRow {
  mark: '+' | '−' | '~'
  text: string
  hint?: string
}

/** Up to `limit` rows for the "What changed" list, plus how many were left out. */
export function changeRows(change: PlanChange | null | undefined, limit = 6): { rows: ChangeRow[]; more: number } {
  if (!change) return { rows: [], more: 0 }
  const all: ChangeRow[] = [
    ...(change.added || []).map((i): ChangeRow => ({ mark: '+', text: i.label })),
    ...(change.changed || []).map((i): ChangeRow => ({ mark: '~', text: i.label, hint: i.after })),
    ...(change.removed || []).map((i): ChangeRow => ({ mark: '−', text: i.label })),
  ]
  return { rows: all.slice(0, limit), more: Math.max(0, all.length - limit) }
}

export type RowChange = 'added' | 'changed'

/** Which to-do rows the last update touched, keyed `filename|symbol`. */
export function rowChangeIndex(note: PlanUpdateNote | null | undefined): Map<string, RowChange> {
  const out = new Map<string, RowChange>()
  if (!note || note.kind !== 'updated' || !note.change) return out
  for (const i of note.change.added || []) out.set(`${i.filename || ''}|${i.symbol || ''}`, 'added')
  for (const i of note.change.changed || []) out.set(`${i.filename || ''}|${i.symbol || ''}`, 'changed')
  return out
}

export function rowChangeFor(
  index: Map<string, RowChange>,
  task: { filename?: string; symbol?: string },
): RowChange | null {
  return index.get(`${task.filename || ''}|${task.symbol || ''}`) || null
}

/** "just now", "3 min ago". Empty when there is no timestamp. */
export function agoLabel(at: number | null | undefined, now: number): string {
  if (!at) return ''
  const sec = Math.max(0, Math.round((now - at) / 1000))
  if (sec < 45) return 'just now'
  const min = Math.round(sec / 60)
  if (min < 60) return `${min} min ago`
  const hr = Math.round(min / 60)
  if (hr < 24) return `${hr} hr ago`
  return `${Math.round(hr / 24)} d ago`
}
