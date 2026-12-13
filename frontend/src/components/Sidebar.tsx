import React, { useEffect, useId, useState, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useAppStore } from '../stores/appStore'
import { useAuthStore } from '../stores/authStore'
import { api } from '../api/client'
import { ChatSession, FileNode, Repository, SessionFile } from '../types'
import { toast } from '../lib/toast'
import { saveBlob } from '../lib/saveBlob'
import { ContextPanel } from './ContextPanel'
import { GitHubPanel } from './GitHubPanel'
import { LinearPanel } from './LinearPanel'
import { VercelPanel } from './VercelPanel'
import { RailwayPanel } from './RailwayPanel'
import { AwsTerminalPanel } from './AwsTerminalPanel'
import { useThemeStore } from '../stores/themeStore'
import { Add, Chat, CloudOff, Close, Code, CreateNewFolder, DarkMode, Delete, Description, Download, Edit, FileUpload, FolderOpen, GitHub, KeyboardArrowDown, KeyboardArrowLeft, KeyboardArrowRight, LightMode, Logout, MoreHoriz, Palette, Psychology, Public, PushPin, Search, Settings } from '@mui/icons-material';
import FolderOutlined from '@mui/icons-material/FolderOutlined'
import AccountTreeOutlined from '@mui/icons-material/AccountTreeOutlined'
import { FileFilterTabs, NewBadge, FileKindGlyph, matchesFileFilter, fileCounts, isCreatedFile, isEditedFile, DiffStatsBadge, isSpreadsheetFile } from '../lib/fileClassify'
import { fileMetaLabel } from '../lib/fileMeta'
import { applyStagedToFiles, latestStagedEdits, stagedCountsFor } from '../lib/stagedFiles'
import { DownloadSessionButton } from './DownloadSessionButton'
import { DataLabModal } from './DataLabModal'
import { GitHubCommitModal } from './GitHubCommitModal'
import { githubFileModifiedSincePush } from '../lib/githubBranch'
import { AddFromRepo, OpenFolderModal } from './Repositories'
import { isLocalInstall } from '../lib/openFolder'

// ── File icon helper ─────────────────────────────────────────────────────────
const FILE_ICONS: Record<string, string> = {
  '.py': '🐍', '.js': '🟨', '.ts': '🔷', '.tsx': '⚛️', '.jsx': '⚛️',
  '.go': '🐹', '.rs': '🦀', '.java': '☕', '.cs': '💜', '.cpp': '🔵', '.c': '🔵',
  '.html': '🌐', '.css': '🎨', '.scss': '🎨', '.json': '📋', '.md': '📝',
  '.sh': '⚡', '.bash': '⚡', '.sql': '🗄️', '.yaml': '⚙️', '.yml': '⚙️',
  '.toml': '⚙️', '.env': '🔑', '.gitignore': '🙈', '.lock': '🔒',
}
function fileIcon(node: FileNode) {
  if (node.type === 'dir') return null
  return FILE_ICONS[node.extension || ''] || '📄'
}

// ── File Tree Node ────────────────────────────────────────────────────────────
function FileTreeNode({ node, depth = 0 }: { node: FileNode; depth?: number }) {
  const [expanded, setExpanded] = useState(depth < 1)
  const { setActiveFile, setRightTab } = useAppStore()
  const isDir = node.type === 'dir'
  const indent = depth * 14

  const handleClick = async () => {
    if (isDir) { setExpanded(!expanded); return }
    try {
      const file = await api.files.read(node.path)
      setActiveFile(file)
      setRightTab('editor')
    } catch (e: any) {
      toast.error('Cannot open file', e.message)
    }
  }

  return (
    <div>
      <div
        onClick={handleClick}
        className="flex items-center gap-1.5 py-[3px] pr-2 rounded-md text-[13px] cursor-pointer select-none group transition-colors hover:bg-overlay"
        style={{ paddingLeft: `${8 + indent}px` }}
      >
        {isDir ? (
          <span className="text-faint w-3 flex-shrink-0">
            {expanded ? <KeyboardArrowDown sx={{ fontSize: 11 }} /> : <KeyboardArrowRight sx={{ fontSize: 11 }} />}
          </span>
        ) : (
          <span className="w-3 flex-shrink-0" />
        )}
        <span className="text-[11px] flex-shrink-0">{isDir ? (expanded ? '📂' : '📁') : fileIcon(node)}</span>
        <span className={`truncate ${isDir ? 'text-accent font-medium' : 'text-ink'}`}>{node.name}</span>
        {node.size && node.size > 50000 && (
          <span className="ml-auto text-[10px] text-faint flex-shrink-0">{Math.round(node.size / 1024)}k</span>
        )}
      </div>
      {isDir && expanded && node.children?.map((child) => (
        <FileTreeNode key={child.path} node={child} depth={depth + 1} />
      ))}
    </div>
  )
}

// ── Timestamp helper ──────────────────────────────────────────────────────────
function relativeTime(iso: string): string {
  if (!iso) return ''
  const diff = Date.now() - new Date(iso).getTime()
  const mins = Math.floor(diff / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  const days = Math.floor(hrs / 24)
  if (days < 7) return days === 1 ? 'yesterday' : `${days}d ago`
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

// ── Session Item ──────────────────────────────────────────────────────────────
const chatFocus = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent'

function SessionItem({ session, active, isSessionStreaming, onLoad, onDelete, onRename, selectMode, selected, onToggleSelect }: {
  session: ChatSession; active: boolean; isSessionStreaming?: boolean
  onLoad: () => void; onDelete: () => void; onRename: (title: string) => void
  selectMode?: boolean; selected?: boolean; onToggleSelect?: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(session.title)
  const inputRef = useRef<HTMLInputElement>(null)
  const rowRef = useRef<HTMLButtonElement>(null)
  const metaId = useId()

  useEffect(() => { if (editing) inputRef.current?.focus() }, [editing])

  const commitRename = () => {
    if (draft.trim() && draft !== session.title) onRename(draft.trim())
    setEditing(false)
  }

  const handleClick = () => {
    if (editing) return
    if (selectMode && onToggleSelect) {
      onToggleSelect()
      return
    }
    onLoad()
  }

  const title = session.title || 'Untitled Chat'
  const leading = selectMode ? (
        <span aria-hidden="true" className={`shrink-0 mt-0.5 w-4 h-4 rounded border flex items-center justify-center ${
          selected
            ? 'bg-accent border-accent'
            : 'border-muted'
        }`}>
          {selected && (
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" className="text-base" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
              <polyline points="20 6 9 17 4 12" />
            </svg>
          )}
        </span>
      ) : (
        <Chat sx={{ fontSize: 15 }} className={`shrink-0 mt-0.5 ${active ? 'text-accent' : 'text-muted'}`} />
      )
  const meta = (
    <span id={metaId} className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[11px] leading-tight text-muted">
      <span>{session.message_count} {session.message_count === 1 ? 'msg' : 'msgs'}</span>
      {session.created_at && <><span aria-hidden="true">·</span><span>{relativeTime(session.created_at)}</span></>}
    </span>
  )

  return (
    <li className="min-w-0 py-px">
      <div className={`group relative flex min-w-0 items-start rounded-lg border transition-colors ${
        selected || active ? 'border-accent/40 bg-accent/10' : 'border-transparent hover:bg-overlay'
      } ${active && !selectMode ? 'before:absolute before:inset-y-2 before:left-0 before:w-0.5 before:rounded-full before:bg-accent before:pointer-events-none' : ''}`}>
        {editing ? (
          <div className="flex min-w-0 flex-1 items-start gap-2 px-2 py-1.5">
            {leading}
            <div className="min-w-0 flex-1">
              <input
                ref={inputRef}
                aria-label="Chat title"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' && e.key !== 'Escape') return
                  e.preventDefault()
                  if (e.key === 'Enter') commitRename()
                  else setEditing(false)
                  requestAnimationFrame(() => rowRef.current?.focus())
                }}
                onBlur={commitRename}
                className="w-full min-w-0 bg-base border border-accent/50 text-ink text-[13px] rounded px-1.5 py-0.5 outline-none"
              />
              {meta}
            </div>
          </div>
        ) : (
          <button
            ref={rowRef}
            type="button"
            aria-label={isSessionStreaming ? `${title}, streaming` : title}
            aria-describedby={metaId}
            aria-current={!selectMode && active ? true : undefined}
            aria-pressed={selectMode ? !!selected : undefined}
            onClick={handleClick}
            className={`flex min-h-11 min-w-0 flex-1 items-start gap-2 rounded-lg px-2 py-1.5 text-left ${chatFocus}`}
          >
            {leading}
            <span className="min-w-0 flex-1">
              <span className="flex items-start gap-1.5">
                <span className={`min-w-0 text-[13px] leading-snug [overflow-wrap:anywhere] ${active ? 'font-semibold text-ink' : 'font-medium text-ink/90'}`}>{title}</span>
                {isSessionStreaming && <span aria-hidden="true" className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-accent motion-safe:animate-pulse" title="Streaming..." />}
              </span>
              {meta}
            </span>
          </button>
        )}
        {!editing && !selectMode && (
          <div className="flex shrink-0 items-center pr-0.5 pt-1 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100">
            <button
              type="button"
              onClick={() => { setDraft(session.title); setEditing(true) }}
              className={`btn-icon h-6 w-6 ${chatFocus}`} title="Rename" aria-label={`Rename ${title}`}
            ><Edit sx={{ fontSize: 12 }} /></button>
            <button
              type="button"
              onClick={onDelete}
              className={`btn-icon h-6 w-6 hover:text-danger ${chatFocus}`} title="Delete" aria-label={`Delete ${title}`}
            ><Delete sx={{ fontSize: 12 }} /></button>
          </div>
        )}
      </div>
    </li>
  )
}

// ── Session List ──────────────────────────────────────────────────────────────
const folderCard = 'min-w-0 rounded-lg border border-border bg-overlay/50'

function ChatGroupHeading({ title, count }: { title: string; count: number }) {
  return (
    <h2 className="mb-1.5 flex items-center justify-between gap-2 px-0.5 text-[11px] font-semibold uppercase tracking-wider text-muted">
      {title}<span aria-hidden="true" className="tabular-nums tracking-normal">{count}</span>
    </h2>
  )
}

function FolderChats({ id, hidden, name, children }: { id?: string; hidden?: boolean; name: string; children: React.ReactNode }) {
  return (
    <ul
      id={id}
      hidden={hidden}
      aria-label={`Chats in ${name}`}
      className="border-t border-border py-1 pl-6 pr-1 [&>li]:relative [&>li]:before:absolute [&>li]:before:-left-2.5 [&>li]:before:top-[22px] [&>li]:before:w-2 [&>li]:before:border-t [&>li]:before:border-muted/45 [&>li]:after:absolute [&>li]:after:-left-2.5 [&>li]:after:inset-y-0 [&>li]:after:border-l [&>li]:after:border-muted/45 [&>li:last-child]:after:bottom-auto [&>li:last-child]:after:h-[23px]"
    >
      {!hidden && children}
    </ul>
  )
}

function SessionGroups({
  sessions, repositories, activeSessionId, collapsed, menuRepoId, setMenuRepoId, toggleCollapsed, onNewChat, onChanged, renderSession, searching,
}: {
  sessions: ChatSession[]
  repositories: Repository[]
  activeSessionId: string | null
  collapsed: Set<string>
  menuRepoId: string | null
  setMenuRepoId: (id: string | null) => void
  toggleCollapsed: (id: string) => void
  onNewChat: (id: string) => void
  onChanged: () => void
  renderSession: (s: ChatSession) => React.ReactNode
  searching: boolean
}) {
  const groupId = useId()
  const activeRepos = repositories.filter(r => !r.removed)
  const removedRepos = repositories.filter(r => r.removed && sessions.some(s => s.repository_id === r.id))
  const known = new Set(repositories.map(r => r.id))
  const loose = sessions.filter(s => !s.repository_id || !known.has(s.repository_id))
  const orphans = new Map<string, ChatSession[]>()
  const plain: ChatSession[] = []
  for (const session of loose) {
    if (session.repository_id && !known.has(session.repository_id)) {
      const list = orphans.get(session.repository_id) || []
      list.push(session)
      orphans.set(session.repository_id, list)
    } else {
      plain.push(session)
    }
  }
  const rename = async (repo: Repository) => {
    const name = window.prompt('Folder name', repo.name)
    if (!name || name.trim() === repo.name) return
    try {
      await api.repositories.update(repo.id, { name: name.trim() })
      onChanged()
    } catch (e: any) {
      toast.error('Could not rename', e.message)
    }
  }
  const linkSuggested = async (repo: Repository) => {
    const suggestion = repo.suggested_github
    if (!suggestion) return
    try {
      await api.repositories.update(repo.id, { github_owner: suggestion.owner, github_repo: suggestion.repo })
      onChanged()
      toast.success('GitHub linked', `${suggestion.owner}/${suggestion.repo}`)
    } catch (e: any) {
      toast.error('Could not link GitHub', e.message)
    }
  }
  return (
    <div className="space-y-4">
      {activeRepos.length > 0 && <section aria-label="Open folders">
      <ChatGroupHeading title="Open folders" count={activeRepos.length} />
      <ul className="space-y-2">
      {activeRepos.map((repo, index) => {
        const items = sessions.filter(s => s.repository_id === repo.id)
        const closed = collapsed.has(repo.id)
        const hasActive = closed && items.some(s => s.id === activeSessionId)
        const branch = repo.branch || repo.default_branch
        const bodyId = `${groupId}-folder-${index}`
        return (
          <li key={repo.id} className={folderCard}>
            <div className="flex min-w-0 items-center gap-0.5 p-1">
              <button type="button" aria-expanded={!closed} aria-controls={bodyId} className={`flex min-h-10 min-w-0 flex-1 items-start gap-1.5 rounded-md px-1 py-1.5 text-left hover:bg-overlay ${chatFocus}`} onClick={() => toggleCollapsed(repo.id)}>
                {closed ? <KeyboardArrowRight sx={{ fontSize: 13 }} className="mt-0.5 shrink-0 text-muted" /> : <KeyboardArrowDown sx={{ fontSize: 13 }} className="mt-0.5 shrink-0 text-muted" />}
                {closed ? <FolderOutlined sx={{ fontSize: 16 }} className={`shrink-0 ${repo.missing ? 'text-danger' : 'text-muted'}`} /> : <FolderOpen sx={{ fontSize: 16 }} className={`shrink-0 ${repo.missing ? 'text-danger' : 'text-muted'}`} />}
                <span className="min-w-0">
                  <span className="block text-[14px] font-bold leading-tight text-ink [overflow-wrap:anywhere]">{repo.name}</span>
                  {(branch || repo.github_linked || repo.missing) && <span className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[11px] leading-tight text-muted">
                    {branch && <span className="flex min-w-0 items-start gap-1"><AccountTreeOutlined sx={{ fontSize: 11 }} className="mt-px shrink-0" /><span className="min-w-0 [overflow-wrap:anywhere]">{branch}</span></span>}
                    {repo.github_linked && <GitHub sx={{ fontSize: 11 }} aria-label="GitHub linked" />}
                    {repo.missing && <span className="text-danger">Missing</span>}
                  </span>}
                  <span className="sr-only">{items.length} {searching ? 'matching ' : ''}{items.length === 1 ? 'chat' : 'chats'}{hasActive ? ', contains the current chat' : ''}</span>
                </span>
              </button>
              {hasActive && <span aria-hidden="true" title="Contains the current chat" className="mx-0.5 h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />}
              <span aria-hidden="true" title={`${items.length} ${searching ? 'matching ' : ''}${items.length === 1 ? 'chat' : 'chats'}`} className="shrink-0 rounded-md border border-border bg-overlay px-1.5 py-px text-[11px] font-semibold tabular-nums text-muted">{items.length}</span>
              <button type="button" className={`btn-icon h-8 w-7 shrink-0 ${chatFocus}`} title="New chat in this folder" aria-label={`New chat in ${repo.name}`} onClick={() => onNewChat(repo.id)}>
                <Add sx={{ fontSize: 15 }} />
              </button>
              <button type="button" className={`btn-icon h-8 w-7 shrink-0 ${chatFocus}`} title="Folder actions" aria-label={`Actions for ${repo.name}`} aria-expanded={menuRepoId === repo.id} onClick={() => setMenuRepoId(menuRepoId === repo.id ? null : repo.id)}>
                <MoreHoriz sx={{ fontSize: 16 }} />
              </button>
            </div>
            {menuRepoId === repo.id && (
              <div className="mx-2 mb-1 rounded-lg border border-border bg-surface p-1 text-[12px] shadow-modal">
                <button type="button" className="block w-full rounded px-2 py-1 text-left hover:bg-overlay" onClick={() => { setMenuRepoId(null); rename(repo) }}>Rename</button>
                {repo.suggested_github && !repo.github_linked && (
                  <button type="button" className="block w-full rounded px-2 py-1 text-left hover:bg-overlay" onClick={() => { setMenuRepoId(null); linkSuggested(repo) }}>
                    Link {repo.suggested_github.owner}/{repo.suggested_github.repo}
                  </button>
                )}
                {repo.github_linked && (
                  <button type="button" className="block w-full rounded px-2 py-1 text-left hover:bg-overlay" onClick={async () => { setMenuRepoId(null); await api.repositories.update(repo.id, { unlink_github: true }); onChanged() }}>Unlink GitHub</button>
                )}
                <button type="button" className="block w-full rounded px-2 py-1 text-left hover:bg-overlay" onClick={async () => { setMenuRepoId(null); await api.repositories.update(repo.id, { auto_apply: !repo.auto_apply }); onChanged() }}>
                  {repo.auto_apply ? 'Turn off auto-apply' : 'Turn on auto-apply'}
                </button>
                <button type="button" className="block w-full rounded px-2 py-1 text-left text-danger hover:bg-danger/10" onClick={async () => { setMenuRepoId(null); await api.repositories.remove(repo.id); onChanged() }}>Remove from sidebar</button>
              </div>
            )}
            <FolderChats id={bodyId} hidden={closed} name={repo.name}>
              {items.length ? items.map(renderSession) : <li className="flex min-h-11 items-center px-2 text-[12px] text-muted">{searching ? 'No matching chats' : 'No chats in this folder yet'}</li>}
            </FolderChats>
          </li>
        )
      })}
      </ul>
      </section>}
      {(removedRepos.length > 0 || orphans.size > 0) && <section className="border-t border-border pt-3 first:border-t-0 first:pt-0" aria-label="Removed folders">
      <ChatGroupHeading title="Removed folders" count={removedRepos.length + orphans.size} />
      <div className="space-y-2">
      {removedRepos.map((repo) => {
        const items = sessions.filter(s => s.repository_id === repo.id)
        return (
          <div key={repo.id} className={folderCard}>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 py-1.5">
              <FolderOutlined sx={{ fontSize: 14 }} className="shrink-0 text-muted" />
              <span className="min-w-0 flex-1 text-[13px] font-semibold text-ink [overflow-wrap:anywhere]">{repo.name}</span>
              <button
                type="button"
                className="text-[11px] font-semibold text-accent"
                onClick={async () => {
                  await api.repositories.update(repo.id, { restore: true })
                  onChanged()
                }}
              >
                Restore
              </button>
              <button
                type="button"
                className="text-[11px] font-semibold text-danger"
                title="Forget this folder for good. Its chats stay as plain chats. Files on disk are not touched."
                onClick={async () => {
                  if (!window.confirm(`Remove "${repo.name}" for good?\n\nIts ${items.length} chat${items.length === 1 ? '' : 's'} will stay as plain chats. Files on disk are not touched.`)) return
                  try {
                    await api.repositories.remove(repo.id, true)
                    onChanged()
                  } catch (e: any) {
                    toast.error('Could not remove folder', e.message)
                  }
                }}
              >
                Remove for good
              </button>
            </div>
            <FolderChats name={repo.name}>{items.map(renderSession)}</FolderChats>
          </div>
        )
      })}
      {[...orphans.entries()].map(([id, items]) => (
        <div key={id} className={folderCard}>
          <div className="px-2 py-1.5 text-[12px] font-semibold text-muted">Folder removed</div>
          <FolderChats name="removed folder">{items.map(renderSession)}</FolderChats>
        </div>
      ))}
      </div>
      </section>}
      {plain.length > 0 && (
        <section className="border-t border-border pt-3 first:border-t-0 first:pt-0" aria-label="Unfiled chats">
          <ChatGroupHeading title="Unfiled chats" count={plain.length} />
          <ul>{plain.map(renderSession)}</ul>
        </section>
      )}
    </div>
  )
}

function SessionList() {
  const { sessions, setSessions, activeSessions, setActiveSession, setMessages, streamingSessions, setSidebarPinned, settings, repositories, setRepositories, setOpenFolderOpen, setSettingsOpen, setSettingsInitialTab } = useAppStore()
  const [collapsedRepos, setCollapsedRepos] = useState<Set<string>>(new Set())
  const [menuRepoId, setMenuRepoId] = useState<string | null>(null)
  const localInstall = isLocalInstall(settings)
  const [searchQuery, setSearchQuery] = useState('')
  const searchRef = useRef<HTMLInputElement>(null)
  const [searchResults, setSearchResults] = useState<any[]>([])
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null)
  const [pendingDeleteFileCount, setPendingDeleteFileCount] = useState(0)
  const [deleteConfirmLoading, setDeleteConfirmLoading] = useState(false)

  // Multi-select state
  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [pendingBulkDelete, setPendingBulkDelete] = useState(false)
  const [bulkDeleteFileCount, setBulkDeleteFileCount] = useState(0)
  const [bulkDeleteLoading, setBulkDeleteLoading] = useState(false)

  const loadSessions = () => api.chat.getSessions().then(setSessions).catch(() => {})

  // On login/mount: make sure the user lands in a chat automatically instead
  // of having to press "New Chat". Reuse an existing empty chat if one exists
  // (avoids stacking blank sessions on every login), otherwise create one.
  // On any failure, degrade gracefully to the old behavior (manual New Chat).
  useEffect(() => {
    (async () => {
      try {
        const list = await api.chat.getSessions()
        setSessions(list)
        if (useAppStore.getState().activeSessions) return  // already in a chat
        const empty = list.find((s: any) => !s.message_count)
        if (empty) {
          setActiveSession(empty.id)
          setMessages([])
          return
        }
        const s = await api.chat.createSession({ title: 'New Chat' })
        setActiveSession(s.id)
        setMessages([])
        await loadSessions()
      } catch { /* graceful: user can still press New Chat */ }
    })()
  }, [])

  useEffect(() => {
    if (!localInstall) return
    api.repositories.list(true).then(setRepositories).catch(() => {})
  }, [localInstall])

  const newSession = async (repositoryId?: string | null) => {
    try {
      const explicit = typeof repositoryId === 'string' || repositoryId === null
      const inherited = explicit
        ? repositoryId
        : sessions.find(s => s.id === activeSessions)?.repository_id
      const s = await api.chat.createSession({ title: 'New Chat', repository_id: inherited || undefined })
      await loadSessions()
      setActiveSession(s.id)
      setMessages([])
    } catch (e: any) {
      toast.error('Failed to create chat', e.message)
    }
  }

  const loadSession = async (id: string) => {
    setActiveSession(id)
    try {
      const msgs = await api.chat.getMessages(id)
      setMessages(msgs)
    } catch { setMessages([]) }
  }

  const deleteSessionById = async (id: string) => {
    try {
      await api.chat.deleteSession(id)
      useAppStore.getState().markPlansOrphaned([id])
      if (activeSessions === id) { setActiveSession(null); setMessages([]) }
      await loadSessions()
      toast.success('Chat deleted')
    } catch (e: any) {
      toast.error('Delete failed', e.message)
    }
  }

  const promptDeleteSession = async (id: string) => {
    const session = sessions.find((s: any) => s.id === id)
    const cachedMsgs = Number(session?.message_count || 0)
    const cachedFiles = Number(session?.file_count || 0)
    // Fast path: list_sessions already carries counts — avoid a /files round
    // trip for the common case. Only re-fetch when both look empty so a stale
    // file_count after upload cannot silent-delete attached files.
    let fileCount = cachedFiles
    if (cachedMsgs === 0 && cachedFiles === 0) {
      try {
        fileCount = (await api.sessionFiles.list(id)).length
      } catch {
        fileCount = 0
      }
    }
    if (cachedMsgs === 0 && fileCount === 0) {
      await deleteSessionById(id)
      return
    }
    setPendingDeleteFileCount(fileCount)
    setPendingDeleteId(id)
  }

  const confirmDeleteSession = async () => {
    if (!pendingDeleteId) return
    setDeleteConfirmLoading(true)
    try {
      await deleteSessionById(pendingDeleteId)
    } finally {
      setDeleteConfirmLoading(false)
      setPendingDeleteId(null)
      setPendingDeleteFileCount(0)
    }
  }

  const renameSession = async (id: string, title: string) => {
    try {
      await api.chat.renameSession(id, title)
      await loadSessions()
    } catch (e: any) {
      toast.error('Rename failed', e.message)
    }
  }

  // ── Multi-select handlers ───────────────────────────────────
  const toggleSelectMode = () => {
    if (selectMode) {
      setSelectedIds(new Set())
      setPendingBulkDelete(false)
      setBulkDeleteFileCount(0)
    } else {
      // Pin the sidebar open so hover-collapse cannot unmount SessionList
      // (and wipe selection / hide the confirm modal) mid multi-select.
      setSidebarPinned(true)
    }
    setSelectMode(!selectMode)
  }

  const toggleSelect = (id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const selectAll = () => {
    setSelectedIds(new Set(filteredSessions.map(s => s.id)))
  }

  const deselectAll = () => {
    setSelectedIds(new Set())
  }

  const deleteSessionsByIds = async (ids: string[]) => {
    const result = await api.chat.deleteSessions(ids)
    const deleted = new Set(result.deleted || [])
    if (deleted.size) useAppStore.getState().markPlansOrphaned(Array.from(deleted))
    if (activeSessions && deleted.has(activeSessions)) {
      setActiveSession(null)
      setMessages([])
    }
    await loadSessions()
    const count = deleted.size
    if (count > 0) {
      toast.success(`Deleted ${count} chat${count > 1 ? 's' : ''}`)
    }
    if (result.errors?.length) {
      toast.error('Some chats could not be deleted', `${result.errors.length} failed`)
    }
    setSelectedIds(new Set())
    setSelectMode(false)
  }

  const promptBulkDelete = async () => {
    if (selectedIds.size === 0 || bulkDeleteLoading) return
    // Immediate feedback — previously the button did nothing visible while
    // N sequential /files calls ran, so delete looked broken.
    setBulkDeleteLoading(true)
    try {
      const ids = Array.from(selectedIds)
      let totalFiles = 0
      let anyHasContent = false
      const maybeEmpty: string[] = []

      for (const id of ids) {
        const session = sessions.find((s: any) => s.id === id)
        const msgCount = Number(session?.message_count || 0)
        const fileCount = Number(session?.file_count || 0)
        if (msgCount > 0 || fileCount > 0) {
          anyHasContent = true
          totalFiles += fileCount
        } else {
          maybeEmpty.push(id)
        }
      }

      // Only network-check sessions that look empty in the cached list
      // (stale file_count after upload). Parallel, not sequential.
      if (maybeEmpty.length) {
        const lists = await Promise.all(
          maybeEmpty.map(id => api.sessionFiles.list(id).catch(() => [] as SessionFile[]))
        )
        for (const files of lists) {
          totalFiles += files.length
          if (files.length > 0) anyHasContent = true
        }
      }

      if (!anyHasContent) {
        await deleteSessionsByIds(ids)
        return
      }
      setBulkDeleteFileCount(totalFiles)
      setPendingBulkDelete(true)
    } catch (e: any) {
      toast.error('Bulk delete failed', e.message)
    } finally {
      setBulkDeleteLoading(false)
    }
  }

  const confirmBulkDelete = async () => {
    setBulkDeleteLoading(true)
    try {
      await deleteSessionsByIds(Array.from(selectedIds))
    } catch (e: any) {
      toast.error('Bulk delete failed', e.message)
    } finally {
      setBulkDeleteLoading(false)
      setPendingBulkDelete(false)
      setBulkDeleteFileCount(0)
    }
  }

  useEffect(() => {
    if (searchQuery.trim() === '') { setSearchResults([]); return }
    const timer = setTimeout(async () => {
      try {
        const response = await api.chat.search(searchQuery)
        const data = response as any
        setSearchResults(data.results ?? data ?? [])
      } catch { setSearchResults([]) }
    }, 400)
    return () => clearTimeout(timer)
  }, [searchQuery])

  const searching = searchQuery.trim() !== ''
  const filteredSessions = searching
    ? sessions.filter(s => (s.title || '').toLowerCase().includes(searchQuery.toLowerCase()))
    : sessions

  const deleteModal = pendingDeleteId ? createPortal(
    <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60 backdrop-blur-sm">
      <div className="bg-surface border border-border rounded-2xl shadow-2xl shadow-black/40 p-6 w-full max-w-sm mx-4">
        <div className="flex items-start gap-3 mb-4">
          <div className="shrink-0 w-10 h-10 rounded-full bg-red-500/15 border border-red-500/25 flex items-center justify-center">
            <svg className="w-5 h-5 text-red-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
          </div>
          <div>
            <h3 className="text-[15px] font-semibold text-ink mb-1">Delete this chat?</h3>
            <p className="text-[13px] text-muted leading-relaxed">
              This will permanently delete all chat history
              {pendingDeleteFileCount > 0 && (
                <> and <span className="text-red-400 font-medium">{pendingDeleteFileCount} file{pendingDeleteFileCount !== 1 ? 's' : ''}</span> attached to this session</>
              )}.
              {' '}Plans from this chat are kept and stay searchable. Plans can&apos;t be deleted yet.
              {' '}This cannot be undone.
            </p>
          </div>
        </div>
        <div className="flex gap-2 justify-end">
          <button
            onClick={() => { setPendingDeleteId(null); setPendingDeleteFileCount(0) }}
            className="px-4 py-2 rounded-lg text-[13px] font-medium text-muted border border-border hover:bg-surface-alt transition-colors"
          >Cancel</button>
          <button
            onClick={confirmDeleteSession}
            disabled={deleteConfirmLoading}
            className="px-4 py-2 rounded-lg text-[13px] font-semibold bg-red-500/90 hover:bg-red-500 text-white border border-red-500/50 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >{deleteConfirmLoading ? 'Deleting…' : 'Delete Chat'}</button>
        </div>
      </div>
    </div>,
    document.body,
  ) : null

  const bulkDeleteModal = pendingBulkDelete ? createPortal(
    <div className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60 backdrop-blur-sm">
      <div className="bg-surface border border-border rounded-2xl shadow-2xl shadow-black/40 p-6 w-full max-w-sm mx-4">
        <div className="flex items-start gap-3 mb-4">
          <div className="shrink-0 w-10 h-10 rounded-full bg-red-500/15 border border-red-500/25 flex items-center justify-center">
            <svg className="w-5 h-5 text-red-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
            </svg>
          </div>
          <div>
            <h3 className="text-[15px] font-semibold text-ink mb-1">Delete {selectedIds.size} chat{selectedIds.size > 1 ? 's' : ''}?</h3>
            <p className="text-[13px] text-muted leading-relaxed">
              This will permanently delete all chat history
              {bulkDeleteFileCount > 0 && (
                <> and <span className="text-red-400 font-medium">{bulkDeleteFileCount} file{bulkDeleteFileCount !== 1 ? 's' : ''}</span> across {selectedIds.size} session{selectedIds.size > 1 ? 's' : ''}</>
              )}              {bulkDeleteFileCount === 0 && <> for {selectedIds.size} session{selectedIds.size > 1 ? 's' : ''}</>}.
              {' '}Plans from these chats are kept and stay searchable. Plans can&apos;t be deleted yet.
              {' '}This cannot be undone.
            </p>
          </div>
        </div>
        <div className="flex gap-2 justify-end">
          <button
            onClick={() => { setPendingBulkDelete(false); setBulkDeleteFileCount(0) }}
            className="px-4 py-2 rounded-lg text-[13px] font-medium text-muted border border-border hover:bg-surface-alt transition-colors"
          >Cancel</button>
          <button
            onClick={confirmBulkDelete}
            disabled={bulkDeleteLoading}
            className="px-4 py-2 rounded-lg text-[13px] font-semibold bg-red-500/90 hover:bg-red-500 text-white border border-red-500/50 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >{bulkDeleteLoading ? 'Deleting…' : `Delete ${selectedIds.size} Chat${selectedIds.size > 1 ? 's' : ''}`}</button>
        </div>
      </div>
    </div>,
    document.body,
  ) : null

  return (
    <nav aria-label="Chat navigation" className="flex flex-col h-full min-h-0">
      <div className="shrink-0 space-y-2 border-b border-border px-2.5 pb-3 pt-2.5">
        <div className="flex gap-2">
          <button aria-label="New Chat" onClick={() => newSession()} className="btn-primary min-h-10 min-w-0 flex-1 justify-start gap-2 whitespace-nowrap px-2.5">
            <Add sx={{ fontSize: 16 }} /> New Chat
            <kbd aria-hidden="true" className="ml-auto rounded bg-base/10 px-1 font-mono text-[10px]">⌘N</kbd>
          </button>
          <button
            onClick={toggleSelectMode}
            aria-pressed={selectMode}
            className={`flex items-center justify-center rounded-lg border px-2.5 text-[12px] font-semibold transition-colors ${chatFocus} ${
              selectMode ? 'border-accent/40 bg-accent/10 text-ink' : 'border-border bg-overlay text-ink hover:bg-base'
            }`}
            title={selectMode ? 'Cancel selection' : 'Select chats'}
          >
            {selectMode ? 'Done' : 'Select'}
          </button>
        </div>
        {localInstall ? (
          <button
            type="button"
            aria-label="Open Folder"
            onClick={() => setOpenFolderOpen(true)}
            className={`flex min-h-9 w-full items-center gap-2 rounded-lg border border-border bg-overlay px-2.5 text-left text-[13px] font-semibold text-ink hover:bg-base ${chatFocus}`}
          >
            <FolderOpen sx={{ fontSize: 15 }} /> Open Folder
            <kbd aria-hidden="true" className="ml-auto font-mono text-[10px] text-muted">⌘O</kbd>
          </button>
        ) : settings?.is_hosted ? (
          <div className="px-0.5 py-1 text-[11px] text-muted leading-snug">
            Open Folder is available when SurgicalAI is installed on your computer.{' '}
            <button type="button" className="text-accent font-semibold" onClick={() => { setSettingsInitialTab('github'); setSettingsOpen(true) }}>
              Connect GitHub
            </button>
          </div>
        ) : null}
        <div className="flex min-h-9 min-w-0 items-center gap-2 rounded-lg border border-border bg-base px-2.5 text-muted focus-within:border-accent">
          <Search sx={{ fontSize: 15 }} className="shrink-0" />
          <input
            ref={searchRef}
            type="text"
            aria-label="Search chats"
            placeholder="Search chats…"
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
            className="min-w-0 flex-1 bg-transparent py-1 text-[13px] text-ink outline-none placeholder:text-muted"
          />
          {searchQuery && (
            <button
              type="button"
              aria-label="Clear chat search"
              className={`btn-icon -mr-1 h-6 w-6 shrink-0 ${chatFocus}`}
              onClick={() => { setSearchQuery(''); searchRef.current?.focus() }}
            ><Close sx={{ fontSize: 14 }} /></button>
          )}
        </div>
      </div>

      {/* Multi-select action bar */}
      {selectMode && (
        <div className="shrink-0 px-3 py-2 border-b border-border bg-surface/80 flex items-center gap-2">
          <button
            onClick={selectedIds.size === filteredSessions.length && filteredSessions.length > 0 ? deselectAll : selectAll}
            className="text-[11px] text-accent font-semibold hover:underline"
          >
            {selectedIds.size === filteredSessions.length && filteredSessions.length > 0 ? 'Deselect All' : 'Select All'}
          </button>
          <span className="text-[11px] text-muted ml-auto">
            {selectedIds.size} selected
          </span>
          {selectedIds.size > 0 && (
            <button
              onClick={promptBulkDelete}
              disabled={bulkDeleteLoading}
              className="flex items-center gap-1 text-[11px] font-semibold text-danger hover:bg-danger/10 px-2 py-1 rounded-md transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <Delete sx={{ fontSize: 12 }} /> {bulkDeleteLoading ? 'Working…' : 'Delete'}
            </button>
          )}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto px-2.5 pb-4 pt-3">
        {searching && filteredSessions.length === 0 && searchResults.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-20 gap-2 text-muted">
            <span className="text-xs">No matches</span>
          </div>
        ) : filteredSessions.length === 0 && repositories.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-32 gap-2 text-muted">
            <Chat sx={{ fontSize: 24 }} className="opacity-40" />
            <span className="text-xs">No chats yet</span>
          </div>
        ) : (
          <SessionGroups
            sessions={filteredSessions}
            repositories={localInstall ? repositories : []}
            searching={searching}
            activeSessionId={activeSessions}
            collapsed={collapsedRepos}
            menuRepoId={menuRepoId}
            setMenuRepoId={setMenuRepoId}
            toggleCollapsed={(id) => setCollapsedRepos(prev => {
              const next = new Set(prev)
              if (next.has(id)) next.delete(id)
              else next.add(id)
              return next
            })}
            onNewChat={(id) => newSession(id)}
            onChanged={() => api.repositories.list(true).then(setRepositories).catch(() => {})}
            renderSession={(s) => (
              <SessionItem
                key={s.id}
                session={s}
                active={activeSessions === s.id}
                isSessionStreaming={!!streamingSessions[s.id]?.isStreaming}
                onLoad={() => loadSession(s.id)}
                onDelete={() => promptDeleteSession(s.id)}
                onRename={(title) => renameSession(s.id, title)}
                selectMode={selectMode}
                selected={selectedIds.has(s.id)}
                onToggleSelect={() => toggleSelect(s.id)}
              />
            )}
          />
        )}
      {searchResults.length > 0 && (
        <section aria-label="Message matches" className="mt-3 border-t border-border pt-3">
          <ChatGroupHeading title="Message matches" count={searchResults.length} />
          <div className="flex flex-col gap-1">
            {searchResults.map((result, index) => (
              <button
                key={result.message_id ?? result.id ?? index}
                type="button"
                className={`w-full rounded-lg px-2 py-1.5 text-left hover:bg-overlay ${chatFocus}`}
                onClick={() => { setActiveSession(result.session_id ?? result.id); setMessages([]) }}
              >
                <div className="text-[13px] font-medium [overflow-wrap:anywhere]">{result.session_name ?? result.name ?? 'Untitled'}</div>
                <div className="line-clamp-2 text-xs text-muted [overflow-wrap:anywhere]">{result.content_snippet ?? result.snippet ?? ''}</div>
              </button>
            ))}
          </div>
        </section>
      )}
      </div>

      {deleteModal}
      {bulkDeleteModal}
    </nav>
  )
}

// ── Session Files Panel ───────────────────────────────────────────────────────
const FILE_TYPE_ICONS: Record<string, string> = {
  '.py': '🐍', '.js': '🟨', '.ts': '🔷', '.tsx': '⚛️', '.jsx': '⚛️',
  '.go': '🐹', '.rs': '🦀', '.java': '☕', '.cs': '💜', '.cpp': '🔵', '.c': '🔵',
  '.html': '🌐', '.css': '🎨', '.scss': '🎨', '.json': '📋', '.md': '📝',
  '.sh': '⚡', '.sql': '🗄️', '.yaml': '⚙️', '.yml': '⚙️', '.toml': '⚙️',
}
function getFileIcon(filename: string) {
  const ext = '.' + filename.split('.').pop()?.toLowerCase()
  return FILE_TYPE_ICONS[ext] || '📄'
}

function diskConflictReason(reason: string) {
  if (reason === 'drift') return 'Changed on disk since this chat loaded it'
  if (reason === 'missing') return 'Missing from the folder'
  return 'Saving would overwrite what is in the folder'
}

function DiskStateBadge({ state }: { state?: string | null }) {
  if (state === 'pending') {
    return (
      <span title="Edited in this chat. Not written to the folder yet." className="text-[9px] font-medium px-1.5 py-0.5 rounded-md bg-accent/10 text-accent shrink-0 whitespace-nowrap">
        Not saved
      </span>
    )
  }
  if (state === 'applied') {
    return (
      <span title="Matches the folder." className="text-[9px] font-medium px-1.5 py-0.5 rounded-md bg-overlay text-faint shrink-0 whitespace-nowrap">
        On disk
      </span>
    )
  }
  if (state === 'conflict') {
    return (
      <span title="The folder copy changed after this chat loaded it, so saving would overwrite it." className="text-[9px] font-medium px-1.5 py-0.5 rounded-md bg-danger/10 text-danger shrink-0 whitespace-nowrap">
        Changed on disk
      </span>
    )
  }
  if (state === 'missing') {
    return (
      <span title="This file is gone from the folder. Saving would recreate it." className="text-[9px] font-medium px-1.5 py-0.5 rounded-md bg-danger/10 text-danger shrink-0 whitespace-nowrap">
        Missing
      </span>
    )
  }
  return null
}

function SessionFilesPanel() {
  const { sessionFiles, setSessionFiles, removeSessionFile, addSessionFile, fileFilter, activeSessions, settings, sessions, repositories, messages } = useAppStore()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [importing, setImporting] = useState(false)
  const [applying, setApplying] = useState(false)
  const [conflicts, setConflicts] = useState<{ id: string; filename: string; reason: string }[]>([])
  const [datalabFile, setDatalabFile] = useState<SessionFile | null>(null)
  const [showCommitModal, setShowCommitModal] = useState(false)
  const activeRepoId = sessions.find(s => s.id === activeSessions)?.repository_id || ''
  const activeRepo = repositories.find(r => r.id === activeRepoId) || null
  const repoMode = !!settings && !settings.is_hosted && !!activeRepo
  const unsaved = sessionFiles.filter(f => f.disk_state === 'pending')
  const drifted = sessionFiles.filter(f => f.disk_state === 'conflict')
  const missingOnDisk = sessionFiles.filter(f => f.disk_state === 'missing')
  const needsSave = unsaved.length + drifted.length + missingOnDisk.length > 0
  // Import Folder reads from a path on the *server's* disk (see
  // routers/files.py:_get_workspace_root). On a local install the server IS
  // the user's machine, so this is a real "open my project" action. On a
  // hosted (Vercel/Railway) instance the server is a remote container, so
  // this path can never reach the user's laptop — surfacing the button there
  // would be actively misleading, so it's hidden entirely (server tells us
  // via settings.is_hosted, same signal that gates workspace_path editing).
  const canImportFolder = !settings?.is_hosted && !repoMode

  const refreshFiles = async () => {
    if (!activeSessions) return
    const files = await api.sessionFiles.list(activeSessions)
    setSessionFiles(files)
  }

  const applyDisk = async (force: boolean) => {
    if (!activeSessions) return
    setApplying(true)
    try {
      const result = await api.sessionFiles.apply(activeSessions, undefined, force)
      if (result.conflicts?.length && !force) {
        setConflicts(result.conflicts)
      } else {
        setConflicts([])
        const n = result.applied?.length || 0
        if (n) toast.success(`Saved ${n} file${n === 1 ? '' : 's'} to the folder`)
        else toast.info('Nothing to apply')
      }
      await refreshFiles()
    } catch (e: any) {
      toast.error('Apply failed', e.message)
    } finally {
      setApplying(false)
    }
  }
  const stagedEdits = latestStagedEdits(
    activeSessions ? messages.filter(m => m.session_id === activeSessions) : messages,
  )
  const listedFiles = applyStagedToFiles(sessionFiles, stagedEdits, activeSessions || '')
  const counts = fileCounts(listedFiles)
  const visibleFiles = listedFiles.filter(f => matchesFileFilter(f, fileFilter))
  const hasGithubFiles = sessionFiles.some(f => f.github_meta)
  const hasOutOfSync = sessionFiles.some(f => githubFileModifiedSincePush(f))

  const handleRemove = async (file: SessionFile) => {
    if (!activeSessions || file.id.startsWith('staged:')) return
    try {
      await api.sessionFiles.delete(activeSessions, file.id)
      removeSessionFile(file.id)
    } catch (e: any) {
      toast.error('Remove failed', e?.message)
    }
  }

  const handleImportFolder = async () => {
    if (!activeSessions || importing) return
    setImporting(true)
    try {
      const result = await api.sessionFiles.importFolder(activeSessions)
      await api.sessionFiles.list(activeSessions).then(setSessionFiles)

      const skippedTotal = result.skipped_edited.length + result.skipped_too_large.length + result.skipped_session_cap.length + result.failed.length
      if (result.imported_count === 0 && skippedTotal === 0) {
        toast.info('No files found', `${result.folder} has no importable code files (or everything is already up to date).`)
      } else {
        const bits: string[] = []
        if (result.skipped_edited.length) bits.push(`${result.skipped_edited.length} kept (already edited here)`)
        if (result.skipped_too_large.length) bits.push(`${result.skipped_too_large.length} too large`)
        if (result.skipped_session_cap.length) bits.push(`${result.skipped_session_cap.length} skipped (session limit reached)`)
        if (result.failed.length) bits.push(`${result.failed.length} failed to read`)
        if (result.truncated) bits.push(`stopped at 500 files — import a subfolder for the rest`)
        toast.success(
          `Imported ${result.imported_count} file${result.imported_count !== 1 ? 's' : ''}`,
          bits.length ? bits.join(' · ') : `From ${result.folder}`
        )
      }
    } catch (e: any) {
      toast.error('Import folder failed', e.message)
    } finally {
      setImporting(false)
    }
  }

  const handleDownload = async (file: SessionFile) => {
    try {
      if (file.session_id) {
        await api.sessionFiles.download(file.session_id, file.id, file.filename)
      } else if (file.content != null) {
        saveBlob(new Blob([file.content], { type: 'text/plain' }), file.filename)
      }
    } catch { /* silent */ }
  }

  const handleUpload = (files: FileList | null) => {
    if (!files) return
    Array.from(files).forEach(file => {
      const reader = new FileReader()
      reader.onload = (e) => {
        const content = e.target?.result as string
        const lineCount = content.split('\n').length
        addSessionFile({
          id: `${file.name}-${Date.now()}`,
          session_id: '',
          filename: file.name,
          language: file.name.split('.').pop() || 'text',
          lines: lineCount,
          symbol_count: 0,
          created_at: new Date().toISOString(),
          content,
        })
      }
      reader.readAsText(file)
    })
  }

  return (
    <div className="flex flex-col h-full">
      <div className="h-10 px-2.5 border-b border-border flex items-center gap-2 shrink-0">
        <span className="text-[11px] text-muted tabular-nums truncate">
          {listedFiles.length > 0
            ? `${listedFiles.length} file${listedFiles.length > 1 ? 's' : ''}`
            : 'No files yet'}
        </span>
        <div className="ml-auto flex items-center gap-0.5 shrink-0">
          {hasGithubFiles && (
            <button
              type="button"
              onClick={() => setShowCommitModal(true)}
              className={`inline-flex items-center gap-1 h-7 px-2 rounded-md text-[11px] font-semibold border transition-colors whitespace-nowrap shrink-0 ${
                hasOutOfSync
                  ? 'bg-warning/20 hover:bg-warning/30 text-warning border-warning/40'
                  : 'bg-overlay hover:bg-overlay text-ink border-border'
              }`}
              title={hasOutOfSync ? 'You have unpushed changes' : 'Push changes to GitHub'}
            >
              <GitHub sx={{ fontSize: 13 }} />
              Push
            </button>
          )}
          {activeSessions && sessionFiles.length >= 2 && (
            <DownloadSessionButton
              compact
              sessionId={activeSessions}
              sessionFiles={sessionFiles}
            />
          )}
          {repoMode && activeSessions && activeRepo && (
            <AddFromRepo sessionId={activeSessions} repoId={activeRepo.id} onAdded={() => { refreshFiles().catch(() => {}) }} />
          )}
          {canImportFolder && (
            <button
              type="button"
              onClick={handleImportFolder}
              disabled={importing || !activeSessions}
              className="btn-icon disabled:opacity-50 disabled:cursor-not-allowed"
              title={importing ? 'Importing…' : 'Import every code file from your configured workspace folder (skips node_modules, venv, .git, etc.)'}
              aria-label={importing ? 'Importing folder' : 'Import folder'}
            >
              <CreateNewFolder sx={{ fontSize: 15 }} />
            </button>
          )}
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1 h-7 px-2 rounded-md bg-accent/10 text-accent text-[11px] font-semibold hover:bg-accent/20 transition-colors whitespace-nowrap shrink-0"
            title="Upload files"
          >
            <FileUpload sx={{ fontSize: 13 }} /> Add
          </button>
        </div>
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept=".py,.js,.ts,.tsx,.jsx,.go,.rs,.java,.cs,.cpp,.c,.h,.html,.css,.scss,.json,.md,.sh,.sql,.yaml,.yml,.toml,.txt,.env,.rb,.php,.swift,.kt"
          className="hidden"
          onChange={(e) => handleUpload(e.target.files)}
        />
      </div>
      {listedFiles.length > 0 && (
        <div className="px-3 py-2 border-b border-border/60">
          <FileFilterTabs counts={counts} size="sm" />
        </div>
      )}
      <div className="flex-1 overflow-y-auto py-1">
        {listedFiles.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full gap-3 px-4 text-center pb-8">
            <div className="w-12 h-12 rounded-2xl bg-surface flex items-center justify-center">
              <Description sx={{ fontSize: 22 }} className="text-muted/70" />
            </div>
            <div>
              <p className="text-[13px] font-semibold text-muted">No files in this chat</p>
              <p className="text-[11px] text-faint mt-1 leading-relaxed">
                {canImportFolder
                  ? <>Drop files into the chat, click <strong className="text-muted/70">Add</strong>, or import
                      your whole project folder at once</>
                  : <>Drop files into the chat, or click <strong className="text-muted/70">Add</strong> to upload some</>}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {canImportFolder && (
                <button
                  onClick={handleImportFolder}
                  disabled={importing || !activeSessions}
                  className="mt-1 flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent text-white text-[12px] font-semibold hover:bg-accent/90 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <CreateNewFolder sx={{ fontSize: 12 }} /> {importing ? 'Importing…' : 'Import Folder'}
                </button>
              )}
              <button
                onClick={() => fileInputRef.current?.click()}
                className="mt-1 flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent/10 text-accent text-[12px] font-semibold hover:bg-accent/20 transition-colors border border-accent/20"
              >
                <FileUpload sx={{ fontSize: 12 }} /> Upload files
              </button>
            </div>
          </div>
        ) : visibleFiles.length === 0 ? (
          <div className="px-4 py-6 text-center text-[12px] text-muted/60">
            No {fileFilter === 'new' ? 'new' : fileFilter === 'edited' ? 'AI-edited' : 'current'} files in this chat
          </div>
        ) : (
          <div className="px-2 py-1 space-y-0.5">
            {visibleFiles.map(file => {
              const staged = stagedCountsFor(file.filename, stagedEdits)
              return (
              <div
                key={file.id}
                className="group flex items-start gap-2 px-2.5 py-2 rounded-lg hover:bg-overlay transition-colors"
              >
                <span className="mt-0.5"><FileKindGlyph file={file} size={16} /></span>
                <div className="flex-1 min-w-0">
                  <p className="text-[12px] font-medium text-ink [overflow-wrap:anywhere]" title={file.repo_path || file.filename}>{file.filename}</p>
                  {(file.lines > 0 || isCreatedFile(file) || isEditedFile(file) || !!file.disk_state || (staged && (staged.added > 0 || staged.removed > 0)) || !file.id.startsWith('staged:')) && (
                    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 mt-0.5">
                      {isCreatedFile(file) && <NewBadge compact />}
                      {!isCreatedFile(file) && isEditedFile(file) && (
                        <span className="flex items-center gap-1 whitespace-nowrap text-[9px] font-medium px-1.5 py-0.5 bg-success/10 text-success border border-success/20 rounded-md shrink-0">
                          <span className="w-1.5 h-1.5 rounded-full bg-success inline-block" /> Edited
                        </span>
                      )}
                      <DiskStateBadge state={file.disk_state} />
                      {staged && (staged.added > 0 || staged.removed > 0) ? (
                        <span className="flex items-center gap-1 whitespace-nowrap text-[9px] font-medium px-1.5 py-0.5 bg-overlay text-muted border border-border rounded-md">
                          {staged.added > 0 && <span className="text-success">+{staged.added}</span>}
                          {staged.removed > 0 && <span className="text-danger">−{staged.removed}</span>}
                        </span>
                      ) : (
                        <DiffStatsBadge fileId={file.id} />
                      )}
                      {fileMetaLabel(file.lines, file.symbol_count) && (
                        <span className="text-[10px] text-faint whitespace-nowrap">{fileMetaLabel(file.lines, file.symbol_count)}</span>
                      )}
                      {!file.id.startsWith('staged:') && (
                        <span className="ml-auto flex items-center gap-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
                          {isSpreadsheetFile(file) && activeSessions && (
                            <button
                              type="button"
                              onClick={() => setDatalabFile(file)}
                              className="text-[10px] font-medium px-1.5 py-0.5 rounded-md text-accent border border-accent/25 hover:bg-accent/10 transition-all flex-shrink-0"
                              title="Edit with DataLab"
                            >DataLab</button>
                          )}
                          <button
                            onClick={() => handleDownload(file)}
                            className="text-faint hover:text-accent transition-all flex-shrink-0"
                            title="Download file"
                          ><Download sx={{ fontSize: 14 }} /></button>
                          <button
                            onClick={() => { void handleRemove(file) }}
                            className="text-faint hover:text-red-400 transition-all flex-shrink-0"
                            title="Remove from chat"
                          ><Close sx={{ fontSize: 13 }} /></button>
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>
              )
            })}
          </div>
        )}
      </div>
      {repoMode && needsSave && (
        <div className="border-t border-border px-3 py-2 flex items-center gap-2">
          <div className="flex-1 min-w-0">
            {unsaved.length > 0 && (
              <p className="text-[11px] text-muted">{unsaved.length} file{unsaved.length === 1 ? '' : 's'} not saved</p>
            )}
            {drifted.length > 0 && (
              <p className="text-[11px] text-danger">{drifted.length} changed on disk</p>
            )}
            {missingOnDisk.length > 0 && (
              <p className="text-[11px] text-danger">{missingOnDisk.length} missing from the folder</p>
            )}
          </div>
          <button type="button" disabled={applying} className="btn-primary px-2 py-1 text-[11px] disabled:opacity-50 shrink-0" onClick={() => applyDisk(false)}>
            {applying ? 'Saving…' : 'Save to folder'}
          </button>
        </div>
      )}
      {conflicts.length > 0 && (
        <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/50 p-4" onClick={() => setConflicts([])}>
          <div role="dialog" aria-modal="true" aria-labelledby="disk-drift-title" className="w-full max-w-sm rounded-xl border border-border bg-surface p-4 shadow-modal" onClick={(e) => e.stopPropagation()}>
            <h2 id="disk-drift-title" className="text-sm font-semibold text-ink">Saving would overwrite the folder</h2>
            <p className="mt-1 text-[12px] text-muted">These files changed, or disappeared, after this chat loaded them. A backup is kept when backups are on.</p>
            <ul className="mt-2 max-h-32 overflow-y-auto text-[12px] text-ink space-y-1">
              {conflicts.map(c => (
                <li key={c.id} className="truncate">
                  <span className="font-medium">{c.filename}</span>
                  <span className="text-muted"> — {diskConflictReason(c.reason)}</span>
                </li>
              ))}
            </ul>
            <div className="mt-3 flex justify-end gap-2">
              <button type="button" className="btn-ghost px-3 text-[12px]" onClick={() => setConflicts([])}>Keep folder</button>
              <button type="button" className="btn-primary px-3 text-[12px]" onClick={() => applyDisk(true)}>Overwrite</button>
            </div>
          </div>
        </div>
      )}
      {datalabFile && activeSessions && (
        <DataLabModal
          sessionId={activeSessions}
          file={datalabFile}
          onClose={() => setDatalabFile(null)}
          onTransformed={() => {
            refreshFiles().catch(() => {})
            setDatalabFile(null)
          }}
        />
      )}
      {showCommitModal && (
        <GitHubCommitModal
          sessionFiles={sessionFiles}
          onClose={() => setShowCommitModal(false)}
          onSuccess={() => {
            setShowCommitModal(false)
            refreshFiles().catch(() => {})
          }}
        />
      )}
    </div>
  )
}

// ── Rail items config ─────────────────────────────────────────────────────────
type TabId = 'sessions' | 'files' | 'github' | 'context' | 'linear' | 'vercel' | 'aws' | 'railway'
const RAIL_ITEMS: { id: TabId; icon: any; label: string; tooltip: string }[] = [
  { id: 'sessions', icon: Chat, label: 'Chats',  tooltip: 'Chats' },
  { id: 'files',    icon: Code,      label: 'Files',  tooltip: 'Session Files' },
  { id: 'github',   icon: GitHub,        label: 'GitHub', tooltip: 'GitHub' },
  { id: 'linear',   icon: LinearIcon,    label: 'Linear', tooltip: 'Linear Issues' },
  { id: 'vercel',   icon: VercelIcon,         label: 'Vercel', tooltip: 'Vercel Deployments' },
  { id: 'aws',      icon: AwsIcon,            label: 'AWS', tooltip: 'AWS CLI' },
  { id: 'railway',  icon: RailwayIcon,        label: 'Railway', tooltip: 'Railway Services' },
  { id: 'context',  icon: Psychology,         label: 'Memory', tooltip: 'Global Memory' },
]
// The in-app browser opens as its own tab in the main column (local install
// only). A hosted deploy cannot reach the user's machine, so the button is
// hidden there.

// ── Vercel icon (inline SVG) ──────────────────────────────────────────────────
function AwsIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden>
      <rect x="2" y="3" width="20" height="18" rx="3" stroke="currentColor" strokeWidth="1.6" />
      <path d="M6.5 15.5c1.8 1.3 3.5 1.8 5.5 1.8s3.7-.5 5.5-1.8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      <path d="M8 8.5h1.6L11 13l1.4-4.5H14" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function VercelIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 512 512" fill="currentColor">
      <path d="M256 48L496 464H16L256 48Z" />
    </svg>
  )
}

// ── Railway icon (inline SVG) ─────────────────────────────────────────────────
function RailwayIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" fill="currentColor">
      <path d="M16 2C8.268 2 2 8.268 2 16s6.268 14 14 14 14-6.268 14-14S23.732 2 16 2zm0 2c6.627 0 12 5.373 12 12S22.627 28 16 28 4 22.627 4 16 9.373 4 16 4zm-5 5v14h3v-5h4l3 5h3.5l-3.2-5.3C23 17 24 15.2 24 13c0-2.2-1.8-4-4-4h-9zm3 2.5h6c.8 0 1.5.7 1.5 1.5s-.7 1.5-1.5 1.5h-6v-3z"/>
    </svg>
  )
}

// ── Sidebar ───────────────────────────────────────────────────────────────────
// Linear icon (inline SVG)
const SIDEBAR_PINNED_KEY = 'surgicalai_sidebar_pinned'
const HOVER_OPEN_DELAY = 150
const HOVER_CLOSE_DELAY = 250

function LinearIcon({ size = 16 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 100 100" fill="currentColor">
      <path d="M1.22541 61.5228c-.2225-.9485.90748-1.5459 1.59638-.857L39.3342 97.1782c.6889.6889.0915 1.8189-.857 1.5964C20.0515 94.2409 5.75949 79.9489 1.22541 61.5228zM.00189135 46.8891c-.01764375.2833.08887225.5599.28957985.7606L52.3503 99.7085c.2007.2007.4773.3072.7606.2896 2.3692-.1476 4.6938-.46 6.9624-.9259.7645-.157 1.0301-1.0963.4782-1.6481L2.57595 39.4485c-.55186-.5519-1.49117-.2863-1.648174.4782-.465666 2.2686-.77832 4.5932-.92588 6.9624zM4.21111 32.217c-.16499.3086-.10307.6839.15059.9278L66.8827 95.7893c.2439.2537.6192.3156.9278.1506 1.8364-.9832 3.6014-2.0639 5.2888-3.2349.5151-.3631.5636-1.0957.1024-1.5569L9.97262 30.8852c-.46113-.4612-1.19376-.4127-1.55688.1024-1.17101 1.6874-2.25171 3.4524-3.23463 5.2294zM12.6587 22.2145c-.3762-.3762-.3762-.9864 0-1.3625C23.1581 10.3514 37.4823 3.48085 53.3921 2.67806c.7845-.04036 1.4361.59114 1.4321 1.37753l-.1701 34.69671c-.0027.5533-.3462 1.0452-.8675 1.2518l-1.7984.7013c-.4897.191-1.0527.0861-1.4368-.2981L12.6587 22.2145zM29.8038 86.8099 13.1901 70.1962c-.5145-.5145-.3991-1.3745.2381-1.7235l18.8163-10.5469c.5501-.3082 1.2311-.1673 1.624.3368l13.2584 17.0328c.3929.5041.3241 1.2137-.1594 1.6327l-15.5549 13.4605c-.4998.4325-1.2729.3819-1.7088-.1287z"/>
    </svg>
  )
}

// Shown instead of VercelPanel/RailwayPanel while Offline Mode is on — those
// integrations need real internet access to Vercel/Railway's cloud APIs,
// which Offline Mode intentionally doesn't assume. No network calls fire.
function OfflineModeDisabledPanel({ name }: { name: string }) {
  return (
    <div className="flex flex-col items-center justify-center h-full gap-2 px-6 text-center">
      <div className="w-10 h-10 rounded-full bg-overlay flex items-center justify-center text-muted">
        <CloudOff sx={{ fontSize: 18 }} />
      </div>
      <p className="text-sm font-medium text-ink">{name} is unavailable in Offline Mode</p>
      <p className="text-xs text-faint max-w-[220px]">
        {name} needs internet access to reach its cloud API. Turn off Offline Mode in Settings
        to reconnect.
      </p>
    </div>
  )
}

export function Sidebar() {
  const {
    sidebarTab, setSidebarTab, setSettingsOpen, sessionFiles, sidebarPanelOpen, setSidebarPanelOpen,
    imageStudioOpen, setImageStudioOpen, sidebarPinned: pinned, setSidebarPinned: persistPinned,
    settings, setBrowserOpen, browserOpen,
  } = useAppStore()
  const deployRail = useAppStore(s => s.deployRail)
  const { theme, toggleTheme } = useThemeStore()
  const { user, logout } = useAuthStore()

  useEffect(() => {
    if (settings?.is_hosted) return
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || !e.shiftKey || e.key.toLowerCase() !== 'b') return
      e.preventDefault()
      setBrowserOpen(!useAppStore.getState().browserOpen)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [settings?.is_hosted, setBrowserOpen])

  // Offline Mode (local Ollama model) has no internet access to Vercel/Railway's
  // cloud APIs by design — rather than let those panels spin/error against a
  // network that isn't there, disable them proactively with a clear message.
  const offlineModeActive = !!settings?.ollama_enabled
  const CLOUD_ONLY_TABS: TabId[] = ['vercel', 'aws', 'railway']
  // Same is_hosted signal that already gates Import Folder (session file
  // panel) — a Chrome CDP connection can only ever reach localhost, so this
  // tile would be actively misleading on a hosted Vercel/Railway deploy.
  const visibleRailItems = RAIL_ITEMS

  // `pinned` = user has explicitly (manually) expanded the panel — persists
  // across reloads (sourced from the app store, which persists it to
  // localStorage). `hovering` = transient hover-preview flyout (Cloudflare-
  // style), never persisted, auto-collapses shortly after the mouse leaves.
  const [hovering, setHovering] = useState(false)
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const userMenuRef = useRef<HTMLDivElement>(null)
  const openTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // Sync external open requests (e.g. from NewFileCard "Add to session")
  useEffect(() => {
    if (sidebarPanelOpen) {
      persistPinned(true)
      setSidebarPanelOpen(false)
    }
  }, [sidebarPanelOpen, setSidebarPanelOpen])

  // Close user menu on outside click
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target as Node)) {
        setUserMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  // Clear any pending hover timers on unmount to avoid state updates after unmount
  useEffect(() => {
    return () => {
      if (openTimerRef.current) clearTimeout(openTimerRef.current)
      if (closeTimerRef.current) clearTimeout(closeTimerRef.current)
    }
  }, [])

  const cancelTimers = () => {
    if (openTimerRef.current) { clearTimeout(openTimerRef.current); openTimerRef.current = null }
    if (closeTimerRef.current) { clearTimeout(closeTimerRef.current); closeTimerRef.current = null }
  }

  // Hover-to-preview: entering the rail/panel area briefly expands the panel
  // (like Cloudflare's dashboard nav) without persisting or reflowing layout,
  // as long as the user hasn't manually pinned it open already.
  const handleMouseEnter = () => {
    if (pinned) return
    cancelTimers()
    openTimerRef.current = setTimeout(() => setHovering(true), HOVER_OPEN_DELAY)
  }

  const handleMouseLeave = () => {
    if (pinned) return
    cancelTimers()
    closeTimerRef.current = setTimeout(() => setHovering(false), HOVER_CLOSE_DELAY)
  }

  const panelVisible = pinned || hovering

  const handleRailClick = (id: TabId) => {
    if (offlineModeActive && CLOUD_ONLY_TABS.includes(id)) return
    cancelTimers()
    if (sidebarTab === id && pinned) {
      // Clicking the already-pinned active tab hides the nav bar entirely.
      persistPinned(false)
      setHovering(false)
    } else {
      setSidebarTab(id)
      persistPinned(true)
    }
  }

  const handleCollapse = () => {
    cancelTimers()
    persistPinned(false)
    setHovering(false)
  }

  // Always-visible rail toggle — expands/collapses the panel regardless of
  // which tab is currently selected, without requiring a hover or a click on
  // a specific nav icon.
  const toggleSidebar = () => {
    cancelTimers()
    if (panelVisible) {
      persistPinned(false)
      setHovering(false)
    } else {
      persistPinned(true)
    }
  }

  const fileCount = sessionFiles.length
  const initials = (user?.username ?? 'U').slice(0, 2).toUpperCase()

  const panelLabel = visibleRailItems.find(r => r.id === sidebarTab)?.label ?? ''

  return (
    <div className="flex h-full relative" onMouseEnter={handleMouseEnter} onMouseLeave={handleMouseLeave}>
      <OpenFolderModal />

      {/* ── Rail (always 44px) ── */}
      <div className="flex flex-col items-center pt-3 pb-3 gap-1 w-[44px] bg-surface border-r border-border flex-shrink-0 z-10">

        {/* Logo mark */}
        <div className="mb-2 flex items-center justify-center w-8 h-8">
          <img src="/surgical-ai-icon.svg" alt="Surgical AI" width={28} height={28} className="w-7 h-7" />
        </div>

        {/* Expand/collapse toggle — always visible, independent of which tab is selected */}
        <button
          onClick={toggleSidebar}
          title={panelVisible ? 'Collapse sidebar' : 'Expand sidebar'}
          className="flex items-center justify-center w-8 h-8 rounded-lg text-muted hover:text-ink hover:bg-overlay transition-all mb-1"
        >
          <KeyboardArrowLeft
            sx={{ fontSize: 16, transition: 'transform 150ms ease', transform: panelVisible ? 'none' : 'rotate(180deg)' }}
          />
        </button>

        {/* Nav icons */}
        {visibleRailItems.map(({ id, icon: Icon, tooltip }) => {
          const isActive = sidebarTab === id && panelVisible
          const badge = id === 'files' && fileCount > 0 ? fileCount : null
          const disabledOffline = offlineModeActive && CLOUD_ONLY_TABS.includes(id)
          const railPhase =
            (id === 'vercel' || id === 'railway') ? deployRail[id] : undefined
          const title = disabledOffline
            ? `${tooltip} — unavailable in Offline Mode`
            : railPhase === 'building'
            ? `${tooltip} — deploy in progress`
            : railPhase === 'error'
            ? `${tooltip} — deploy failed`
            : tooltip
          return (
            <button
              key={id}
              onClick={() => handleRailClick(id)}
              disabled={disabledOffline}
              title={title}
              className={`relative flex items-center justify-center w-8 h-8 rounded-lg transition-all ${
                disabledOffline
                  ? 'text-muted/40 cursor-not-allowed'
                  : isActive
                  ? 'bg-accent/15 text-accent'
                  : 'text-muted hover:text-ink hover:bg-overlay'
              }`}
            >
              <Icon sx={{ fontSize: 17 }} />
              {railPhase && (
                <span
                  aria-hidden
                  className={
                    railPhase === 'error'
                      ? 'deploy-rail-dot deploy-rail-dot-error'
                      : 'deploy-rail-dot deploy-rail-dot-building'
                  }
                />
              )}
              {badge !== null && (
                <span className="absolute -top-0.5 -right-0.5 min-w-[14px] h-[14px] flex items-center justify-center rounded-full bg-accent text-white text-[9px] font-bold px-0.5 leading-none">
                  {badge > 99 ? '99+' : badge}
                </span>
              )}
            </button>
          )
        })}

        {/* Image Studio — opens its own screen, not a sliding panel */}
        <button
          onClick={() => setImageStudioOpen(true)}
          title="Image Studio"
          className={`relative flex items-center justify-center w-8 h-8 rounded-lg transition-all ${
            imageStudioOpen
              ? 'bg-accent/15 text-accent'
              : 'text-muted hover:text-ink hover:bg-overlay'
          }`}
        >
          <Palette sx={{ fontSize: 17 }} />
        </button>

        {/* In-app browser — local install only. Fills the main column. */}
        {!settings?.is_hosted && (
          <button
            onClick={() => setBrowserOpen(!browserOpen)}
            title="Browser"
            className={`relative flex items-center justify-center w-8 h-8 rounded-lg transition-all ${
              browserOpen ? 'bg-accent/15 text-accent' : 'text-muted hover:text-ink hover:bg-overlay'
            }`}
          >
            <Public sx={{ fontSize: 17 }} />
          </button>
        )}

        {/* Spacer */}
        <div className="flex-1" />

        {/* Theme toggle */}
        <button
          onClick={toggleTheme}
          title={theme === 'dark' ? 'Light mode' : 'Dark mode'}
          className="flex items-center justify-center w-8 h-8 rounded-lg text-muted hover:text-ink hover:bg-overlay transition-all"
        >
          {theme === 'dark'
            ? <LightMode sx={{ fontSize: 16 }} />
            : <DarkMode sx={{ fontSize: 16 }} />}
        </button>

        {/* Settings */}
        <button
          onClick={() => setSettingsOpen(true)}
          title="Settings"
          className="flex items-center justify-center w-8 h-8 rounded-lg text-muted hover:text-ink hover:bg-overlay transition-all"
        >
          <Settings sx={{ fontSize: 16 }} />
        </button>

        {/* Avatar + user menu */}
        <div ref={userMenuRef} className="relative mt-1 mb-0.5">
          <button
            onClick={() => setUserMenuOpen(v => !v)}
            title={user?.username ?? 'Account'}
            className="w-7 h-7 rounded-full bg-indigo-600 hover:bg-indigo-500 flex items-center justify-center text-white text-[11px] font-bold transition"
          >
            {initials}
          </button>
          {userMenuOpen && (
            <div className="absolute left-9 bottom-0 w-48 bg-surface border border-border rounded-xl shadow-xl z-50 py-1">
              <div className="px-3 py-2 border-b border-border">
                <p className="text-xs font-semibold text-ink truncate">{user?.username}</p>
                {user?.email && <p className="text-[11px] text-faint truncate">{user.email}</p>}
                {user?.is_admin && (
                  <span className="inline-block mt-0.5 text-[10px] px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-400 font-medium">Admin</span>
                )}
              </div>
              <button
                onClick={() => { logout(); setUserMenuOpen(false) }}
                className="w-full flex items-center gap-2 px-3 py-2 text-xs text-red-400 hover:bg-overlay transition"
              >
                <Logout sx={{ fontSize: 13 }} /> Sign out
              </button>
            </div>
          )}
        </div>
      </div>

      {/* ── Sliding panel ──
           Pinned: part of the flex layout, reflows the main content (manual expand).
           Hover-only: absolutely positioned flyout layered over content, so a quick
           mouseover preview never shifts the rest of the app (Cloudflare-style). */}
      <div
        className={`flex flex-col bg-surface overflow-hidden transition-all duration-200 ease-out ${
          pinned
            ? 'relative flex-1 min-w-0'
            : `absolute left-[44px] top-0 bottom-0 z-20 shadow-2xl shadow-black/20 border-r border-border ${
                hovering ? 'w-72 opacity-100' : 'w-0 opacity-0 pointer-events-none'
              }`
        }`}
      >
        {/* Panel header */}
        <div className="flex items-center justify-between px-3 py-2.5 border-b border-border flex-shrink-0">
          <span className={sidebarTab === 'sessions' ? 'text-sm font-semibold text-ink select-none' : 'text-[11px] font-semibold uppercase tracking-wider text-muted select-none'}>
            {panelLabel}
          </span>
          <div className="flex items-center gap-0.5">
            {!pinned && (
              <button
                onClick={() => persistPinned(true)}
                className="flex items-center justify-center w-5 h-5 rounded text-faint hover:text-accent hover:bg-overlay transition"
                title="Pin sidebar open"
              >
                <PushPin sx={{ fontSize: 12 }} />
              </button>
            )}
            <button
              onClick={handleCollapse}
              className="flex items-center justify-center w-5 h-5 rounded text-faint hover:text-ink hover:bg-overlay transition"
              title={pinned ? 'Collapse panel' : 'Close preview'}
            >
              <KeyboardArrowLeft sx={{ fontSize: 13 }} />
            </button>
          </div>
        </div>

        {/* Panel content */}
        <div className="flex-1 overflow-hidden flex flex-col min-h-0">
          {sidebarTab === 'sessions' && <SessionList />}
          {sidebarTab === 'files'    && <SessionFilesPanel />}
          {sidebarTab === 'context'  && <ContextPanel />}
          {sidebarTab === 'github'   && (
            <GitHubPanel onOpenSettings={() => { setSidebarTab('sessions'); setSettingsOpen(true) }} />
          )}
          {sidebarTab === 'linear'   && (
            <LinearPanel onOpenSettings={() => { setSidebarTab('sessions'); setSettingsOpen(true) }} />
          )}
          {sidebarTab === 'vercel'   && (
            offlineModeActive
              ? <OfflineModeDisabledPanel name="Vercel" />
              : <VercelPanel onOpenSettings={() => { setSidebarTab('sessions'); setSettingsOpen(true) }} />
          )}
          {sidebarTab === 'aws' && (
            offlineModeActive
              ? <OfflineModeDisabledPanel name="AWS" />
              : <AwsTerminalPanel />
          )}
          {sidebarTab === 'railway'  && (
            offlineModeActive
              ? <OfflineModeDisabledPanel name="Railway" />
              : <RailwayPanel onOpenSettings={() => { setSidebarTab('sessions'); setSettingsOpen(true) }} />
          )}
        </div>
      </div>

    </div>
  )
}
