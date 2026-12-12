import { AttachFile, Description, FolderOpen, GitHub } from '@mui/icons-material'
import { AddFromRepo } from './Repositories'
import { useAppStore } from '../stores/appStore'
import { isLocalInstall, recentFolders } from '../lib/openFolder'

type Props = {
  onUpload: () => void
  onOpenFolder: () => void
  onPrompt: (text: string) => void
  onOpenRecentFolder: (path: string) => void
  onFilesAdded?: () => void
  /** Dev preview can force a variant without mutating the store session. */
  previewVariant?: 'hosted' | 'local' | 'folder'
}

export function ChatEmptyState({
  onUpload,
  onOpenFolder,
  onPrompt,
  onOpenRecentFolder,
  onFilesAdded,
  previewVariant,
}: Props) {
  const settings = useAppStore((s) => s.settings)
  const repositories = useAppStore((s) => s.repositories)
  const sessions = useAppStore((s) => s.sessions)
  const activeSessions = useAppStore((s) => s.activeSessions)
  const local = previewVariant === 'hosted' ? false : previewVariant === 'local' || previewVariant === 'folder' ? true : isLocalInstall(settings)
  const hosted = previewVariant === 'hosted' || (!local && !!settings?.is_hosted)

  const activeSession = sessions.find((s) => s.id === activeSessions)
  const activeRepo = activeSession?.repository_id
    ? repositories.find((r) => r.id === activeSession.repository_id && !r.removed)
    : null
  const inFolder = previewVariant === 'folder' || (!!activeRepo && local)

  const recents = local && !inFolder ? recentFolders(repositories, 3) : []

  const folderName = previewVariant === 'folder' ? 'surgicalai' : activeRepo?.name ?? 'Project'
  const folderPath = previewVariant === 'folder' ? '/Users/pm/projects/surgicalai' : activeRepo?.root_path ?? ''
  const branch = previewVariant === 'folder' ? 'main' : (activeRepo?.branch || activeRepo?.default_branch || '')
  const dirty = previewVariant === 'folder' ? false : !!activeRepo?.dirty

  if (inFolder) {
    return (
      <div className="flex flex-col items-center justify-center h-full px-8 py-12 text-center">
        <div className="w-16 h-16 rounded-2xl bg-accent/10 border border-accent/20 flex items-center justify-center mb-4">
          <FolderOpen sx={{ fontSize: 28 }} className="text-accent" />
        </div>
        <h2 className="text-base font-bold text-ink mb-1">{folderName}</h2>
        <p className="text-[11px] font-mono text-faint max-w-sm truncate mb-2">{folderPath}</p>
        <div className="flex flex-wrap items-center justify-center gap-1.5 mb-4">
          {branch && (
            <span className="text-[10px] px-2 py-0.5 rounded-md bg-overlay border border-border text-muted">
              {branch}
            </span>
          )}
          {dirty && (
            <span className="text-[10px] px-2 py-0.5 rounded-md bg-warning/10 border border-warning/30 text-warning">
              Uncommitted changes
            </span>
          )}
          {activeRepo?.github_linked && (
            <span className="text-[10px] px-2 py-0.5 rounded-md bg-overlay border border-border text-muted inline-flex items-center gap-1">
              <GitHub sx={{ fontSize: 11 }} />
              {activeRepo.github_owner}/{activeRepo.github_repo}
            </span>
          )}
        </div>
        <p className="text-sm text-muted leading-relaxed mb-6 max-w-sm">
          Ask anything about {folderName}. The agent can find, search, and read files in the folder.
        </p>
        <div className="flex flex-wrap gap-1.5 justify-center mb-6 max-w-md">
          {[
            'Give me an overview of this project',
            'Find where authentication is defined',
            'What has changed in git?',
          ].map((prompt) => (
            <button
              key={prompt}
              type="button"
              onClick={() => onPrompt(prompt)}
              className="px-2.5 py-1 rounded-lg bg-surface/60 border border-border/60 text-[11px] text-muted hover:text-ink hover:border-border transition-colors"
            >
              {prompt}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center justify-center gap-2">
          {activeSessions && activeRepo && !previewVariant && (
            <AddFromRepo sessionId={activeSessions} repoId={activeRepo.id} onAdded={() => onFilesAdded?.()} />
          )}
          <button
            type="button"
            onClick={onUpload}
            className="flex items-center gap-2 px-3 py-2 rounded-xl text-[12px] font-semibold text-accent bg-accent/10 border border-accent/20 hover:bg-accent/20 transition-colors"
          >
            <AttachFile sx={{ fontSize: 14 }} /> Upload files
          </button>
        </div>
        <ShortcutList local={local} />
      </div>
    )
  }

  return (
    <div className="flex flex-col items-center justify-center h-full px-8 py-12 text-center">
      <div className="w-16 h-16 rounded-2xl bg-accent/10 border border-accent/20 flex items-center justify-center mb-5">
        <img src="/surgical-ai-icon.svg" alt="" width={40} height={40} className="w-10 h-10" />
      </div>
      <h2 className="text-base font-bold text-ink mb-2">SurgicalAI</h2>
      <p className="text-sm text-muted leading-relaxed mb-6 max-w-xs">
        {local
          ? 'Open a project folder on this computer, or upload files, then describe what you want to change.'
          : 'Upload your code files, then describe what you want to change. The AI reads your files and figures out what to edit.'}
      </p>

      {local ? (
        <div className="w-full max-w-sm space-y-2 mb-4">
          <button
            type="button"
            onClick={onOpenFolder}
            className="flex w-full items-start gap-3 px-4 py-3 rounded-xl text-left bg-accent/15 text-ink border border-accent/30 hover:bg-accent/25 transition-colors"
          >
            <FolderOpen sx={{ fontSize: 20 }} className="text-accent mt-0.5 shrink-0" />
            <span>
              <span className="block text-sm font-semibold text-accent">Open a folder</span>
              <span className="block text-[11px] text-muted mt-0.5 leading-snug">
                Work on a project on this computer. Edits stay pending until you apply them.
              </span>
            </span>
          </button>
          <button
            type="button"
            onClick={onUpload}
            className="flex w-full items-start gap-3 px-4 py-3 rounded-xl text-left bg-surface border border-border hover:border-accent/30 transition-colors"
          >
            <AttachFile sx={{ fontSize: 18 }} className="text-muted mt-0.5 shrink-0" />
            <span>
              <span className="block text-sm font-semibold text-ink">Upload files</span>
              <span className="block text-[11px] text-muted mt-0.5">Add one or more files to this chat without opening a folder.</span>
            </span>
          </button>
        </div>
      ) : (
        <button
          type="button"
          onClick={onUpload}
          className="flex items-center gap-2 px-4 py-2.5 bg-accent/20 text-accent border border-accent/30 rounded-xl text-sm font-semibold hover:bg-accent/30 transition-colors mb-6"
        >
          <AttachFile sx={{ fontSize: 15 }} /> Upload files to get started
        </button>
      )}

      {recents.length > 0 && (
        <div className="w-full max-w-sm mb-6 text-left">
          <div className="text-[10px] text-faint uppercase tracking-wider font-semibold mb-2">Recent folders</div>
          <div className="space-y-1">
            {recents.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => onOpenRecentFolder(r.root_path)}
                className="flex w-full items-center gap-2 px-3 py-2 rounded-lg bg-surface/50 border border-border/50 hover:border-accent/30 hover:bg-overlay transition-colors text-left"
              >
                <FolderOpen sx={{ fontSize: 14 }} className="text-muted shrink-0" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[12px] font-semibold text-ink">{r.name}</span>
                  <span className="block truncate font-mono text-[10px] text-faint">{r.root_path}</span>
                </span>
              </button>
            ))}
          </div>
        </div>
      )}

      {(!local || hosted) && (
        <div className="w-full space-y-2 text-left max-w-sm">
          {[
            { ex: 'Upload settings.py', desc: 'then ask: "Add GPT-5 as a model option"' },
            { ex: 'Upload auth.ts, api.ts', desc: 'then ask: "Add rate limiting to all endpoints"' },
            { ex: 'Upload any code file', desc: 'then ask anything — edit, explain, review' },
          ].map(({ ex, desc }) => (
            <div key={ex} className="flex items-start gap-2.5 px-3 py-2 bg-surface/50 rounded-lg border border-border/50">
              <Description sx={{ fontSize: 12 }} className="text-accent mt-0.5 flex-shrink-0" />
              <div>
                <div className="text-[12px] font-semibold text-ink/80">{ex}</div>
                <div className="text-[11px] text-muted/70">{desc}</div>
              </div>
            </div>
          ))}
        </div>
      )}

      {local && !hosted && (
        <div className="w-full max-w-sm mt-4 space-y-2 text-left">
          {[
            { ex: 'Open your repo', desc: 'then ask: "Add rate limiting to all API routes"' },
            { ex: 'Open frontend/', desc: 'then ask: "Find where dark mode is toggled"' },
          ].map(({ ex, desc }) => (
            <div key={ex} className="flex items-start gap-2.5 px-3 py-2 bg-surface/50 rounded-lg border border-border/50">
              <FolderOpen sx={{ fontSize: 12 }} className="text-accent mt-0.5 flex-shrink-0" />
              <div>
                <div className="text-[12px] font-semibold text-ink/80">{ex}</div>
                <div className="text-[11px] text-muted/70">{desc}</div>
              </div>
            </div>
          ))}
        </div>
      )}

      <ShortcutList local={local} />
    </div>
  )
}

function ShortcutList({ local }: { local: boolean }) {
  const rows: [string, string][] = [
    ['⌘↵', 'Send'],
    ['⌘K', 'Focus input'],
    ['⌘N', 'New chat'],
    ['⌘P', 'Upload files'],
    ...(local ? [['⌘O', 'Open folder'] as [string, string]] : []),
    ['Esc', 'Stop'],
  ]
  return (
    <div className="mt-6 w-full max-w-xs space-y-1.5 text-left">
      <div className="text-[10px] text-faint uppercase tracking-wider font-semibold mb-1">Keyboard shortcuts</div>
      {rows.map(([key, desc]) => (
        <div key={key} className="flex items-center gap-2">
          <kbd className="px-1.5 py-0.5 rounded bg-surface border border-border text-[10px] font-mono text-muted">{key}</kbd>
          <span className="text-[11px] text-muted/70">{desc}</span>
        </div>
      ))}
    </div>
  )
}