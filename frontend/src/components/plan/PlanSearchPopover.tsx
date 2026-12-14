import { useEffect, useMemo, useRef, useState } from 'react'
import Close from '@mui/icons-material/Close'
import Search from '@mui/icons-material/Search'
import { api } from '../../api/client'
import { openPlanById } from '../../lib/openPlan'
import { MAX_OPEN_PLAN_TABS } from '../../lib/planTabs'
import { useAppStore } from '../../stores/appStore'

type PlanRow = Awaited<ReturnType<typeof api.chat.searchPlans>>[number]

function relativeTime(iso?: string): string {
  if (!iso) return ''
  const then = new Date(iso).getTime()
  if (!Number.isFinite(then)) return ''
  const minutes = Math.max(0, Math.floor((Date.now() - then) / 60000))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

export function PlanSearchPopover() {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [rows, setRows] = useState<PlanRow[]>([])
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [highlight, setHighlight] = useState('')
  const openIds = useAppStore((s) => s.planTabs.ids)
  const rowRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const requestSeq = useRef(0)

  const close = () => {
    setOpen(false)
    setQuery('')
    setFailed(false)
  }

  useEffect(() => {
    if (!open) return
    const seq = ++requestSeq.current
    const handle = window.setTimeout(() => {
      setLoading(true)
      setFailed(false)
      api.chat.searchPlans(query.trim(), 20).then((found) => {
        if (seq !== requestSeq.current) return
        setRows(found)
        setHighlight((prev) => (found.some((row) => row.id === prev) ? prev : (found[0]?.id || '')))
      }).catch(() => {
        if (seq !== requestSeq.current) return
        setRows([])
        setFailed(true)
      }).finally(() => {
        if (seq === requestSeq.current) setLoading(false)
      })
    }, query.trim() ? 200 : 0)
    return () => window.clearTimeout(handle)
  }, [open, query])

  useEffect(() => {
    if (!highlight) return
    rowRefs.current[highlight]?.scrollIntoView({ block: 'nearest' })
  }, [highlight, rows])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      close()
      return
    }
    if (!rows.length) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const idx = rows.findIndex((row) => row.id === highlight)
      const base = idx >= 0 ? idx : 0
      const next = e.key === 'ArrowDown'
        ? (base + 1) % rows.length
        : (base - 1 + rows.length) % rows.length
      setHighlight(rows[next].id)
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      const hit = rows.find((row) => row.id === highlight) || rows[0]
      if (hit) {
        close()
        void openPlanById(hit.id)
      }
    }
  }

  const footer = useMemo(() => `${openIds.length}/${MAX_OPEN_PLAN_TABS} open`, [openIds.length])

  const tabClass = open
    ? 'relative bg-base text-ink after:absolute after:inset-x-0 after:-bottom-px after:h-px after:bg-base'
    : 'text-muted hover:text-ink hover:bg-overlay/60'

  return (
    <div className="relative shrink-0">
      <button
        type="button"
        title="Search and open your plans"
        aria-label="Plans — search and open"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
        className={`h-7 px-2.5 rounded-t-md text-[12px] font-semibold inline-flex items-center gap-1.5 max-w-[180px] ${tabClass}`}
      >
        <span>Plans</span>
        <Search sx={{ fontSize: 14 }} className="opacity-80" aria-hidden />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={close} />
          <div
            className="absolute left-0 top-full mt-1 z-50 bg-surface border border-border rounded-lg shadow-xl w-[320px] max-h-[360px] flex flex-col overflow-hidden"
            role="dialog"
            aria-label="Search plans"
            onKeyDown={onKeyDown}
          >
            <div className="shrink-0 flex items-center gap-1 px-2 py-1.5 border-b border-border">
              <div className="relative flex-1 min-w-0">
                <span className="absolute left-3 top-1/2 -translate-y-1/2 text-muted pointer-events-none">
                  <Search sx={{ fontSize: 13 }} className="opacity-60" />
                </span>
                <input
                  type="text"
                  autoFocus
                  placeholder="Search my plans"
                  aria-label="Search my plans"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={onKeyDown}
                  className="w-full pl-8 pr-7 py-1 text-[12px] rounded border bg-background border-border focus:outline-none focus:border-accent/50"
                />
                {query && (
                  <button
                    type="button"
                    tabIndex={-1}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-muted hover:text-ink"
                    onClick={() => setQuery('')}
                  >
                    <Close sx={{ fontSize: 13 }} />
                  </button>
                )}
              </div>
            </div>
            <div className="min-h-0 overflow-y-auto py-1">
              {failed ? (
                <div className="flex items-center justify-center py-6 text-[11px] text-muted">Could not load plans</div>
              ) : rows.length === 0 ? (
                <div className="flex items-center justify-center py-6 text-[11px] text-muted">
                  {loading ? 'Searching…' : 'No matches'}
                </div>
              ) : rows.map((row) => {
                const active = row.id === highlight
                const already = openIds.includes(row.id)
                const when = relativeTime(row.updated_at)
                return (
                  <button
                    key={row.id}
                    type="button"
                    ref={(el) => { rowRefs.current[row.id] = el }}
                    onMouseEnter={() => setHighlight(row.id)}
                    onClick={() => { close(); void openPlanById(row.id) }}
                    className={`w-full text-left px-3 py-1.5 ${active ? 'bg-overlay' : 'hover:bg-overlay/60'}`}
                  >
                    <div className="flex items-center gap-2">
                      <span className="truncate text-[13px] text-ink">{row.title || 'Plan'}</span>
                      {already ? <span className="ml-auto text-[10px] text-accent">open</span> : null}
                    </div>
                    <div className="truncate text-[11px] text-muted">
                      {row.orphaned ? 'chat deleted' : (row.chat_title || 'Chat')}
                      {when ? ` · ${when}` : ''}
                      {row.phase && row.phase !== 'idle' ? ` · ${row.phase}` : ''}
                    </div>
                  </button>
                )
              })}
            </div>
            <div className="shrink-0 border-t border-border px-3 py-1 text-[10px] text-muted">{footer}</div>
          </div>
        </>
      )}
    </div>
  )
}