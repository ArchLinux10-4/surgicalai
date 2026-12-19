/** Domain types for a build run. The reducer owns these; components only read them. */

export type RunKind = 'edit' | 'plan' | 'agent'
export type RunStatus = 'pending' | 'working' | 'done' | 'partial' | 'failed' | 'stopped'
export type StepStatus = 'pending' | 'running' | 'done' | 'blocked' | 'skipped'
export type StepKind = 'edit' | 'create' | 'phase' | 'task'

export interface BuildStep {
  id: string
  label: string
  filename: string
  symbol: string
  status: StepStatus
  kind: StepKind
  merged: number
  reason?: string
}

export interface HunkRow {
  t: 'ctx' | 'add' | 'del'
  o: number | null
  n: number | null
  x: string
  elide?: number
}

export interface BuildHunk {
  oldStart: number
  newStart: number
  rows: HunkRow[]
}

export interface LiveFields {
  mode: string
  original: string | null
  oldCode: string
  newCode: string
  startLine: number | null
  endLine: number | null
  rawId: string
}

export interface BuildCard {
  id: string
  streamSeq: number
  stepId: string | null
  planStep: string | null
  filename: string
  symbol: string
  kind: 'edit' | 'new_file'
  status: 'writing' | 'done' | 'dropped'
  hunks: BuildHunk[]
  added: number
  removed: number
  truncated: boolean
  live?: LiveFields
}

export interface BuildRun {
  sessionId: string
  kind: RunKind
  title: string
  status: RunStatus
  visible: boolean
  startedAt: number
  endedAt: number | null
  steps: BuildStep[]
  cards: BuildCard[]
  detail: string
  fileProgress?: string
  thinking: boolean
  error: string
  serverRun: boolean
  settledStreams: number[]
  openStreams: number[]
  accepted: number[]
  hasTaskPlan: boolean
  hasBuildSteps: boolean
  phase: string | null
  planTitles: Record<string, string>
  streamTask: Record<number, string>
  added: number
  removed: number
  files: string[]
}

export interface StepCursor {
  n: number
  total: number
  label: string
}

export function isTerminalStatus(status: RunStatus): boolean {
  return status === 'done' || status === 'partial' || status === 'failed' || status === 'stopped'
}
