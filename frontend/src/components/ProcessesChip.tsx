import { useEffect, useState } from 'react'
import { Terminal } from '@mui/icons-material'
import { api } from '../api/client'
import { parseAnsi, stripAnsi } from '../lib/ansi'
import { buildProcessQuestion, processChipTone, processStatusLabel, selectSessionRows, type AgentProcessRow } from '../lib/processes'
import { useAppStore } from '../stores/appStore'
import { useProcessStore } from '../stores/processStore'

export function ProcessesChip({ sessionId, variant }: { sessionId: string | null; variant: 'desktop' | 'mobile' }) {
  const rows = useProcessStore(s => selectSessionRows(s.bySession, sessionId))
  const approval = useProcessStore(s => s.approval)
  const refresh = useProcessStore(s => s.refresh)
  const stop = useProcessStore(s => s.stop)
  const clear = useProcessStore(s => s.clear)
  const setGitFollowup = useAppStore(s => s.setGitFollowup)
  const [open, setOpen] = useState(false)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [output, setOutput] = useState('')
  const pending = !!(approval && sessionId && approval.sessionId === sessionId)
  const visible = rows.length > 0 || pending
  const tone = processChipTone(rows, pending)
  const needsPoll = open || rows.some(r => r.status === 'running') || pending

  useEffect(() => {
    if (!sessionId || !needsPoll) return
    void refresh(sessionId)
    const t = setInterval(() => { void refresh(sessionId) }, 5000)
    return () => clearInterval(t)
  }, [sessionId, needsPoll, refresh])

  useEffect(() => {
    if (!expanded) { setOutput(''); return }
    let cancelled = false
    const run = async () => {
      const res = await api.processes.output(expanded, 0)
      if (!cancelled) setOutput(stripAnsi(String(res.plain || res.text || '')))
    }
    void run()
    const id = setInterval(run, 2000)
    return () => { cancelled = true; clearInterval(id) }
  }, [expanded])

  if (!visible || !sessionId) return null
  const desktop = variant === 'desktop'
  const dot =
    tone === 'green' ? 'bg-emerald-400 animate-pulse' :
    tone === 'amber' ? 'bg-amber-400' :
    tone === 'red' ? 'bg-red-400' : 'bg-muted/60'

  return (
    <div className="relative">
      <button
        type="button"
        className={desktop
          ? 'h-8 px-2.5 rounded-lg text-xs font-medium flex items-center gap-1.5 hover:bg-overlay/60'
          : 'h-9 px-2.5 rounded-xl text-[11px] font-semibold flex items-center gap-1.5'}
        onClick={() => setOpen(v => !v)}
      >
        <span className={`w-2 h-2 rounded-full ${dot}`} />
        <Terminal sx={{ fontSize: desktop ? 14 : 15 }} />
        <span>Processes</span>
        <span className="text-muted">{rows.length || (pending ? 1 : 0)}</span>
      </button>
      {open && (
        <div className="absolute bottom-full mb-2 right-0 w-[min(92vw,420px)] rounded-xl border border-white/10 bg-[#0c1014] shadow-xl z-50 p-2 text-xs text-[#e6edf3]">
          {rows.map((p: AgentProcessRow) => (
            <div key={p.id} className="border-b border-white/5 py-2 last:border-0">
              <button type="button" className="w-full text-left flex items-center gap-2" onClick={() => setExpanded(expanded === p.id ? null : p.id)}>
                <span className="font-mono truncate flex-1">#{p.seq_no} {p.name || p.command}</span>
                <span className="text-[#9aa4ae]">{processStatusLabel(p)}</span>
              </button>
              <div className="mt-1 flex gap-2 flex-wrap">
                {(p.urls || []).slice(0, 1).map(u => (
                  <a key={u} href={u} target="_blank" rel="noreferrer" className="text-accent">Open</a>
                ))}
                <button type="button" className="text-[#9aa4ae] hover:text-[#e6edf3]" onClick={() => void stop(p.id).then(() => refresh(sessionId))}>Stop</button>
                <button type="button" className="text-[#9aa4ae] hover:text-[#e6edf3]" onClick={() => setGitFollowup(buildProcessQuestion(p))}>Ask agent</button>
                {p.status !== 'running' && (
                  <button type="button" className="text-[#9aa4ae] hover:text-[#e6edf3]" onClick={() => void clear(p.id).then(() => refresh(sessionId))}>Clear</button>
                )}
              </div>
              {expanded === p.id && (
                <pre className="mt-2 max-h-40 overflow-auto rounded bg-black/40 p-2 font-mono text-[10px] whitespace-pre-wrap">
                  {parseAnsi(output).map((seg, i) => (
                    <span key={i} className={seg.className}>{seg.text}</span>
                  ))}
                </pre>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}