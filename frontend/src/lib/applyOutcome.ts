/**
 * Apply All result summary. Pure, so the status bar and the tests share it.
 * Names every failed file and never says "nothing was applied" for a batch
 * where other files were saved.
 */

export interface FileApplyResult {
  name: string
  applied: number
  failed: number
  error?: string
  /** True when a compound edit group was rejected in full (overlapping anchors). */
  atomic?: boolean
}

export type ApplySeverity = 'none' | 'success' | 'partial' | 'error'

export interface ApplySummary {
  severity: ApplySeverity
  title: string
  lines: string[]
}

export const ATOMIC_CONFLICT_HINT =
  'Two edits to the same lines conflict. Nothing was changed in this file. Ask the agent to redo this edit.'

export class ApplyAtomicError extends Error {
  failedIds: string[]
  constructor(failedIds: string[] = []) {
    super(ATOMIC_CONFLICT_HINT)
    this.name = 'ApplyAtomicError'
    this.failedIds = failedIds
  }
}

function base(name: string): string {
  return name.split(/[\\/]/).pop() || name
}

export function summarizeApply(files: FileApplyResult[]): ApplySummary {
  const savedFiles = files.filter(f => f.applied > 0)
  const failedFiles = files.filter(f => f.failed > 0 || f.error)
  const changes = savedFiles.reduce((n, f) => n + f.applied, 0)
  if (!files.length) return { severity: 'none', title: 'Nothing to apply', lines: [] }
  const lines = failedFiles.map(f => {
    const why = f.atomic ? ATOMIC_CONFLICT_HINT : (f.error || 'The change could not be applied.')
    return `${base(f.name)}: ${why}`
  })
  if (!failedFiles.length) {
    return {
      severity: 'success',
      title: `Applied ${changes} change${changes === 1 ? '' : 's'} across ${savedFiles.length} file${savedFiles.length === 1 ? '' : 's'}`,
      lines: [],
    }
  }
  if (!savedFiles.length) {
    return { severity: 'error', title: `Not applied: ${failedFiles.length} file${failedFiles.length === 1 ? '' : 's'} failed`, lines }
  }
  return {
    severity: 'partial',
    title: `Applied ${changes} change${changes === 1 ? '' : 's'} in ${savedFiles.length} file${savedFiles.length === 1 ? '' : 's'}; ${failedFiles.length} failed`,
    lines,
  }
}
