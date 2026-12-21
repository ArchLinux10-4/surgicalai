import { api } from '../api/client'
import { assertActiveFile } from '../lib/folderFiles'
import { ApplyAtomicError } from '../lib/applyOutcome'

export type ApplyDestination = 'session_copy' | 'disk'

export type ApplyFailure = {
  id: string
  code: string
  detail: string
}

const FAILURE_COPY: Record<string, string> = {
  already_applied: 'Already applied',
  anchor_not_found: 'The file changed since this edit was generated.',
  file_missing: 'The file is not in this session.',
  write_failed: 'The file could not be saved.',
}

export function applyFailureCopy(code: string | null | undefined): string {
  return FAILURE_COPY[code || ''] || 'The change could not be applied.'
}

export function notifyApplied() {
  window.dispatchEvent(new CustomEvent('sai-applied-refresh'))
}

export async function applyChanges(input: {
  sessionId?: string
  filename: string
  fileId?: string
  changes: any[]
  fileContent: string
  mode: 'one' | 'all'
  save?: boolean
  saveLabel?: string
  expectedSha?: string
}): Promise<{
  appliedIds: string[]
  failed: ApplyFailure[]
  destination: ApplyDestination
  modifiedContent: string
  changed: boolean
  raw: any
}> {
  const body = {
    file_path: input.filename,
    session_id: input.sessionId,
    change_id: input.changes[0]?.id,
    changes: input.changes,
    file_content: input.fileContent,
    // A download never saves. Folder edits acknowledge only in the guarded PUT.
    preview_only: !input.fileId || !!input.expectedSha,
  }
  const raw = input.mode === 'one'
    ? await api.surgical.apply(body)
    : await api.surgical.applyAll(body)
  // Do not save the unchanged source, download it as a successful edit, or
  // mark anything applied when a required group was rejected in full.
  if (raw?.applied_count === 0 && raw?.failed_changes?.some((f: any) => f.atomic_failure)) {
    throw new ApplyAtomicError(raw.failed_changes.map((f: any) => String(f?.change_id || '')).filter(Boolean))
  }
  const failed: ApplyFailure[] = (Array.isArray(raw?.failed_changes) ? raw.failed_changes : []).map((item: any) => {
    const code = item?.code || (item?.already_applied ? 'already_applied' : 'anchor_not_found')
    return {
      id: String(item?.change_id || ''),
      code,
      detail: item?.detail || applyFailureCopy(code),
    }
  })
  const blocking = new Set(failed.filter(item => item.code !== 'already_applied').map(item => item.id))
  const appliedIds = input.changes
    .map(change => change?.id)
    .filter((id: string) => id && !blocking.has(id))
  let destination: ApplyDestination = 'session_copy'
  const modifiedContent = raw?.modified_content
  const changed = typeof modifiedContent === 'string' && modifiedContent !== input.fileContent && raw?.applied_count !== 0
  // An unchanged/invalid result must not trigger an auto-apply of unrelated
  // chat edits. Only an explicit per-change result can establish a no-op.
  if (!changed && !input.changes.every(c => c.id && failed.some(item => item.id === c.id))) {
    throw new Error('No verified change was returned. Review the file before retrying.')
  }
  if (input.save && input.sessionId && input.fileId && changed) {
    assertActiveFile(input.sessionId, input.fileId, input.filename)
    const saved = await api.sessionFiles.update(
      input.sessionId,
      input.fileId,
      modifiedContent,
      input.saveLabel,
      input.expectedSha,
      appliedIds,
      input.mode === 'one' ? input.changes[0] : undefined,
    )
    if (saved?.written_to_disk) destination = 'disk'
  }
  return { appliedIds, failed, destination, modifiedContent, changed, raw }
}
