import type { ChatSession, Repository } from '../types'

export function isLocalInstall(settings?: { is_hosted?: boolean } | null) {
  return !!settings && !settings.is_hosted
}

/** Reuse an empty chat in this folder so blank chats do not pile up. */
export function pickFolderChat(sessions: ChatSession[], repoId: string): ChatSession | null {
  return sessions.find(
    (s) => s.repository_id === repoId && !s.message_count && !(s.file_count ?? 0),
  ) ?? null
}

export function recentFolders(repos: Repository[], limit = 3) {
  return repos.filter((r) => !r.removed && !r.missing).slice(0, limit)
}