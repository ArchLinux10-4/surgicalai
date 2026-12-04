import { api } from '../api/client'
import { useAppStore } from '../stores/appStore'
import { isLocalInstall, pickFolderChat } from './openFolderUtils'

export { isLocalInstall, pickFolderChat, recentFolders } from './openFolderUtils'

function canAbandonChat(sessionId: string | null): boolean {
  if (!sessionId) return false
  const store = useAppStore.getState()
  const session = store.sessions.find((s) => s.id === sessionId)
  if (!session) return false
  if (session.repository_id) return false
  if (session.message_count) return false
  if ((session.file_count ?? 0) > 0) return false
  if (store.messages.length > 0) return false
  if (store.sessionFiles.length > 0) return false
  return true
}

/** Open a folder on disk and switch to a chat inside it (reuse empty chat when possible). */
export async function openFolderChat(path: string) {
  const priorActive = useAppStore.getState().activeSessions
  const repo = await api.repositories.open(path)
  const [repos, sessions] = await Promise.all([
    api.repositories.list(true),
    api.chat.getSessions(),
  ])
  const store = useAppStore.getState()
  store.setRepositories(repos)
  store.setSessions(sessions)
  const existing = pickFolderChat(sessions, repo.id)
  const chat = existing ?? await api.chat.createSession({
    title: 'New Chat',
    repository_id: repo.id,
  })
  if (!existing) {
    store.setSessions(await api.chat.getSessions())
  }
  store.setActiveSession(chat.id)
  store.setMessages([])
  if (canAbandonChat(priorActive) && priorActive !== chat.id) {
    try {
      await api.chat.deleteSession(priorActive!)
      store.setSessions(await api.chat.getSessions())
      if (store.activeSessions === priorActive) {
        store.setActiveSession(chat.id)
      }
    } catch {
      /* non-fatal */
    }
  }
  return repo
}