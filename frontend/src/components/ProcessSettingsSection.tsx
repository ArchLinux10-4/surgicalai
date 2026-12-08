import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { toast } from '../lib/toast'

export function ProcessSettingsSection() {
  const [enabled, setEnabled] = useState(true)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    api.processes.settings()
      .then(s => setEnabled(!!s.enabled))
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [])

  const toggle = async () => {
    const next = !enabled
    setEnabled(next)
    try {
      await api.processes.saveSettings({ enabled: next })
      toast.success(next ? 'Agent processes enabled' : 'Agent processes disabled')
    } catch {
      setEnabled(!next)
      toast.error('Could not update process settings')
    }
  }

  if (loading) return null
  return (
    <section className="border-t border-white/10 pt-4 mt-4">
      <h3 className="text-sm font-semibold text-ink mb-1">Agent processes</h3>
      <p className="text-xs text-muted mb-3">Let agents start long-running commands in a terminal for each chat. Local installs only.</p>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={enabled} onChange={() => void toggle()} />
        Enable process tool
      </label>
    </section>
  )
}