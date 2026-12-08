export type AgentProcessRow = {
  id: string
  session_id: string
  seq_no: number
  name: string
  command: string
  cwd: string
  status: string
  exit_code?: number | null
  started_at?: string
  ended_at?: string
  urls?: string[]
}

/** Shared empty list. Selectors must return a stable reference: zustand 5
 *  re-renders on every new reference, so a fresh `[]` loops forever
 *  (React error #185). */
export const NO_ROWS: AgentProcessRow[] = []

export function selectSessionRows(
  bySession: Record<string, AgentProcessRow[]>,
  sessionId: string | null,
): AgentProcessRow[] {
  return (sessionId ? bySession[sessionId] : undefined) ?? NO_ROWS
}

export function applyProcessUpdate(
  rows: AgentProcessRow[],
  patch: Partial<AgentProcessRow> & { process_id?: string },
): AgentProcessRow[] {
  const id = patch.id || patch.process_id
  if (!id) return rows
  const idx = rows.findIndex(r => r.id === id)
  if (idx < 0) {
    return [...rows, {
      id,
      session_id: String(patch.session_id || ''),
      seq_no: Number(patch.seq_no || rows.length + 1),
      name: String(patch.name || patch.command || 'process'),
      command: String(patch.command || ''),
      cwd: String(patch.cwd || ''),
      status: String(patch.status || 'running'),
      exit_code: patch.exit_code ?? null,
      urls: patch.urls,
    }]
  }
  const next = [...rows]
  next[idx] = { ...next[idx], ...patch, id: next[idx].id }
  return next
}

export function processChipTone(rows: AgentProcessRow[], pendingApproval: boolean): string {
  if (pendingApproval) return 'amber'
  if (rows.some(r => r.status === 'running')) return 'green'
  if (rows.some(r => r.exit_code != null && r.exit_code !== 0)) return 'red'
  return 'neutral'
}

export function processStatusLabel(p: AgentProcessRow): string {
  if (p.status === 'running') return 'running'
  if (p.exit_code != null) return `exited ${p.exit_code}`
  return p.status
}

export function buildProcessQuestion(p: AgentProcessRow): string {
  const label = p.name || p.command
  return `What is process #${p.seq_no} (${label}) doing right now? Read its latest output and summarize.`
}