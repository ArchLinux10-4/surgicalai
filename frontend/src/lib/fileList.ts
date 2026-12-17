import type { SessionFile } from '../types/index.ts'
import { hasMatchingFolderPath } from './fileIdentity.ts'

export const FILE_PAGE_SIZE = 50

export function folderListState(file: SessionFile) {
  if (!hasMatchingFolderPath(file) || (file.repo_path && !file.disk_state)) return 'unavailable'
  return file.disk_state
}

// Ordinary pending saves and automatic refreshes aren't exceptions.
export function needsFileAttention(file: SessionFile) {
  const state = folderListState(file)
  return state === 'conflict' || state === 'missing' || state === 'removed' || state === 'unavailable'
}

function searchable(path: string) {
  return path.replace(/\\/g, '/').toLowerCase()
}

export function fileListPage(files: SessionFile[], query: string, requestedPage: number) {
  const needle = searchable(query.trim())
  const matches = needle ? files.filter(file =>
    searchable(file.filename).includes(needle) ||
    (file.repo_path && file.repo_path !== file.filename && searchable(file.repo_path).includes(needle)),
  ) : files
  // Deletions and folder reconciliation can remove the current page.
  const page = Math.max(0, Math.min(requestedPage, Math.ceil(matches.length / FILE_PAGE_SIZE) - 1))
  const start = page * FILE_PAGE_SIZE
  return { rows: matches.slice(start, start + FILE_PAGE_SIZE), total: matches.length, page, start }
}
