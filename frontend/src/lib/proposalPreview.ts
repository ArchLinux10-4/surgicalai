/** Preview of unapplied changes. Pure rules; Node tests load this file. */

export interface ProposalFile {
  file_id: string
  filename: string
  content: string
}

export interface ProposalStatus {
  available: boolean
  reason: string | null
  message: string
  state: string
  url: string | null
  need_confirm: boolean
  startup_files: string[]
  failures: string[]
  files: ProposalFile[]
  log_tail: string
}

/** The change ids and new file names on one card: what "Preview changes" shows. */
export function cardTargets(result: {
  changes_by_file?: Record<string, { changes?: { id?: string }[] }>
  new_files?: { filename: string }[]
}): string[] {
  return [
    ...Object.values(result.changes_by_file || {}).flatMap(f => (f.changes || []).map(c => c.id || '')),
    ...(result.new_files || []).map(f => f.filename),
  ].filter(Boolean)
}

/** An app path written in a reply, such as `/?variant=2`, opened on the preview server. */
export function proposalPathUrl(base: string | null | undefined, text: string): string | null {
  if (!base || !/^\/(?!\/)[\w\-./?=&#%]*$/.test(text)) return null
  try {
    return new URL(text, base).toString()
  } catch {
    return null
  }
}

export function proposalLine(status: ProposalStatus | null): string {
  if (!status) return ''
  if (status.state === 'starting') return 'Starting a preview of the proposed changes...'
  if (status.state === 'running') return 'Proposed changes, not saved to your folder. Run dev server shows saved files only.'
  if (status.state === 'failed') return status.message || 'The preview server failed.'
  if (!status.available) return [status.message, ...status.failures].filter(Boolean).join(' ')
  return ''
}

/** The file to render in the in-app sandbox when no dev server can run. */
export function sandboxEntry(files: ProposalFile[]): ProposalFile | null {
  const rank = (name: string) => (/\.(tsx|jsx)$/i.test(name) ? 0 : /\.html?$/i.test(name) ? 1 : 2)
  const best = files.filter(f => f.file_id && rank(f.filename) < 2)
  return best.sort((a, b) => rank(a.filename) - rank(b.filename))[0] || null
}
