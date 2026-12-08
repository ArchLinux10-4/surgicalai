import React, { useState, useEffect } from 'react'
import { api } from '../api/client'
import { useAppStore } from '../stores/appStore'

type ReadinessReport = {
  ok: boolean
  message: string
  fix_url: string
  auth?: string
  checks: { name: string; ok: boolean; detail: string }[]
}

/** `refreshKey` changes when the GitHub connection changes, so the strip refetches. */
export function WriteAccessStatus({ refreshKey = 0 }: { refreshKey?: number }) {
  const repoId = useAppStore(s => {
    const sid = s.activeSessions
    return s.sessions.find(session => session.id === sid)?.repository_id || ''
  })
  const [report, setReport] = useState<ReadinessReport | null>(null)
  useEffect(() => {
    if (!repoId) { setReport(null); return }
    let live = true
    api.repositories.gitReadiness(repoId).then(data => { if (live) setReport(data) }).catch(() => { if (live) setReport(null) })
    return () => { live = false }
  }, [repoId, refreshKey])
  if (!repoId || !report) return null
  const labels: Record<string, string> = { contents: 'Contents', pull_requests: 'Pull requests', repository: 'Repository' }
  const failed = report.checks.filter(c => ['repository', 'contents', 'pull_requests'].includes(c.name) && !c.ok)
  const missing = failed.map(c => labels[c.name] || c.name)
  const settingsLabel = report.auth === 'pat' ? 'Open token settings' : 'Open GitHub App settings'
  return (
    <div className={`rounded-md border px-3 py-2 text-xs ${report.ok ? 'border-emerald-800 text-emerald-300' : 'border-amber-800 text-amber-200'}`}>
      <div>
        {report.ok ? 'Write access: OK' : `Missing: ${missing.join(', ') || 'GitHub write'}`}
        {!report.ok && report.fix_url && (
          <>
            {' '}
            <a className="underline" href={report.fix_url} target="_blank" rel="noreferrer">{settingsLabel}</a>
          </>
        )}
      </div>
      {!report.ok && failed[0]?.detail && <div className="mt-1 text-[11px] leading-snug">{failed[0].detail}</div>}
    </div>
  )
}