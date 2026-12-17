type FileRef = { id: string; filename: string; session_id?: string; repo_path?: string | null }

export const identityError = 'This edit no longer matches a file in this chat. Check Files before applying.'

export function hasMatchingFolderPath(file: FileRef) {
  return !file.repo_path || file.repo_path === file.filename
}

// A missing ID can be recovered only by a unique, exact path. A supplied
// ID, even a stale one, must agree with that same path. Never use basename.
export function resolveChangeFile<T extends FileRef>(
  files: T[], sessionId: string, path: string, change: { filename?: string; file_id?: string },
): T | undefined {
  if (!path || (change.filename && change.filename !== path)) return
  const matches = files.filter(f => f.filename === path && (f.session_id === undefined || f.session_id === sessionId))
  if (matches.length !== 1) return
  const row = matches[0]
  if (!hasMatchingFolderPath(row) || !row.id || row.id.startsWith('staged:') || (change.file_id && change.file_id !== row.id)) return
  return row
}

export function verifyFileRead(file: FileRef & {content_sha?: string}, sessionId: string, id: string, path: string) {
  if (!file || file.id !== id || file.session_id !== sessionId || file.filename !== path || !hasMatchingFolderPath(file) || (file.repo_path && !file.content_sha)) {
    throw new Error(identityError)
  }
}
