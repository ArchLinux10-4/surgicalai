import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { CheckCircleOutline, KeyboardArrowLeft, KeyboardArrowRight, Search } from '@mui/icons-material'
import { fileCounts, filterFiles, type FileFilter } from '../lib/fileClassify'
import { FILE_PAGE_SIZE, fileListPage, needsFileAttention } from '../lib/fileList'
import { retryFolderSync, useFolderSyncState } from '../lib/folderSyncState'
import { useAppStore } from '../stores/appStore'
import type { SessionFile } from '../types'

const filters: [FileFilter, string][] = [['all', 'All'], ['current', 'Current'], ['new', 'New'], ['edited', 'Edited']]
const focus = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent'

export function FilePath({ name }: { name: string }) {
  const split = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\')) + 1
  return <span className="[overflow-wrap:anywhere]" title={name}>
    <span className="text-muted font-normal">{name.slice(0, split)}</span><span className="font-semibold text-ink">{name.slice(split)}</span>
  </span>
}

function FolderProgress({ sessionId, disabled, matched }: { sessionId: string; disabled: boolean; matched: boolean }) {
  const { phase, completed, total, updated } = useFolderSyncState(sessionId)
  const streaming = useAppStore(s => s.isStreaming || s.streamingSessions[sessionId]?.isStreaming)
  // Small, successful refreshes need no announcement or layout shift.
  const message = phase === 'syncing' && total >= 10 ? `Updating chat · ${completed.toLocaleString()} of ${total.toLocaleString()}`
    : phase === 'done' && total >= 10 && updated > 0 ? `${updated.toLocaleString()} file${updated === 1 ? '' : 's'} updated in chat`
    : phase === 'deferred' ? 'Chat refresh paused until work or review finishes.'
    : phase === 'error' ? 'Couldn’t refresh from folder' : matched ? 'Chat matches local folder' : ''
  if (!message) return null
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-1.5 text-[11px] text-muted tabular-nums">
      {matched && phase !== 'error' && <CheckCircleOutline aria-hidden className="text-success" sx={{ fontSize: 14 }} />}
      <span role="status" className="min-w-0 flex-1">{message}</span>
      {phase === 'syncing' && <progress aria-label="Files checked" max={total} value={completed}
        className="mt-1 h-1 w-full rounded-full overflow-hidden accent-accent" />}
      {phase === 'error' && !disabled && !streaming && (
        <button type="button" className={`min-h-7 max-sm:min-h-9 font-semibold text-accent hover:underline ${focus}`}
          onClick={() => retryFolderSync()}>Refresh chat</button>
      )}
    </div>
  )
}

/** Both Files panels are keyed by session. Keep transient search, page and
 * exception views local while preserving the shared file-kind selection. */
export function FileList({ files, sessionId, mobile = false, disabled = false, children }: {
  files: SessionFile[]; sessionId: string | null; mobile?: boolean; disabled?: boolean
  children: (file: SessionFile) => ReactNode
}) {
  const filter = useAppStore(s => s.fileFilter)
  const setFilter = useAppStore(s => s.setFileFilter)
  const [query, setQuery] = useState('')
  const [attention, setAttention] = useState(false)
  const [requestedPage, setPage] = useState(0)
  const scroll = useRef<HTMLDivElement>(null)
  const counts = useMemo(() => fileCounts(files), [files])
  const linked = useMemo(() => files.filter(f => !f.outside_path && (f.repo_path || f.disk_state)), [files])
  const exceptions = useMemo(() => files.filter(needsFileAttention), [files])
  const filtered = useMemo(() => attention ? exceptions : filterFiles(files, filter), [attention, exceptions, files, filter])
  const { rows, start, total, page } = useMemo(() => fileListPage(filtered, query, requestedPage), [filtered, query, requestedPage])
  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0
  }, [page, query, filter, attention])
  useEffect(() => {
    if (requestedPage !== page) setPage(page)
  }, [requestedPage, page])

  const paged = total > FILE_PAGE_SIZE
  const pageButton = `h-7 w-7 max-sm:h-9 max-sm:w-9 rounded-md hover:bg-overlay disabled:opacity-30 ${focus}`
  return <>
    <div className="shrink-0 max-h-[55%] overflow-y-auto px-2.5 py-2 border-b border-border/60 space-y-1.5">
      {(files.length > 8 || query) && (
        <label className="flex items-center gap-1.5 px-2 rounded-lg border border-border bg-base text-muted focus-within:border-accent">
          <Search aria-hidden sx={{ fontSize: 15 }} />
          <input type="search" aria-label="Search files by name or path" placeholder="Search files by name or path"
            className="min-w-0 w-full h-8 max-sm:h-10 bg-transparent text-xs max-sm:text-[16px] text-ink placeholder:text-muted outline-none"
            value={query} onChange={e => { setQuery(e.target.value); setPage(0) }}
            onKeyDown={e => {
              if (e.key === 'Escape' && query) { e.stopPropagation(); setQuery(''); setPage(0) }
            }} />
        </label>
      )}
      <div role="group" aria-label="Filter files" className="grid grid-cols-4 gap-0.5 p-0.5 rounded-lg bg-overlay/60">
        {filters.map(([id, label]) => (
          <button type="button" key={id} aria-pressed={!attention && filter === id}
            onClick={() => { setAttention(false); setFilter(id); setPage(0) }}
            className={`flex flex-col items-center justify-center min-h-9 py-1 rounded-md text-[11px] font-medium leading-tight text-muted hover:text-ink aria-pressed:bg-accent/15 aria-pressed:text-accent ${focus}`}>
            {label} <span className="text-[10px] tabular-nums">{counts[id].toLocaleString()}</span>
          </button>
        ))}
      </div>
      {(exceptions.length > 0 || attention) && (
        <button type="button" aria-pressed={attention}
          onClick={() => { setAttention(!attention); setQuery(''); setPage(0) }}
          className={`flex w-full items-center justify-between min-h-7 max-sm:min-h-9 rounded-md px-2 text-[11px] font-medium text-warning bg-warning/10 hover:bg-warning/20 aria-pressed:ring-1 aria-pressed:ring-warning ${focus}`}>
          <span>Needs attention · {exceptions.length}</span><span>{attention ? 'Clear' : 'Show'}</span>
        </button>
      )}
      {sessionId && linked.length > 0 && <FolderProgress sessionId={sessionId} disabled={disabled}
        matched={linked.every(f => f.repo_path === f.filename && f.disk_state === 'applied')} />}
      {(paged || (query.trim() && total > 0)) && (
        <div className="flex items-center gap-1 text-muted text-[11px] tabular-nums">
          <span role="status" className="mr-auto">{paged ? `${(start + 1).toLocaleString()}–${(start + rows.length).toLocaleString()} of ${total.toLocaleString()}` : `${total} match${total === 1 ? '' : 'es'}`}</span>
          {paged && <>
            <button type="button" aria-label="Previous page of files" className={pageButton} disabled={page === 0} onClick={() => setPage(page - 1)}><KeyboardArrowLeft fontSize="small" /></button>
            <button type="button" aria-label="Next page of files" className={pageButton} disabled={start + rows.length >= total} onClick={() => setPage(page + 1)}><KeyboardArrowRight fontSize="small" /></button>
          </>}
        </div>
      )}
    </div>
    <div ref={scroll} className="flex-1 min-h-0 overflow-y-auto">
      {rows.length === 0 ? (
        <p role="status" className="px-4 py-6 text-center text-xs text-muted">
          {query.trim() ? 'No matching files' : attention ? 'No files need attention' : `No ${filter} files in this chat`}
        </p>
      ) : (
        <div className={mobile ? 'py-2' : 'px-2 py-2 space-y-0.5'}>{rows.map(children)}</div>
      )}
    </div>
  </>
}
