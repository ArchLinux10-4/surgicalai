import React, { useState, useEffect, useCallback, useRef } from 'react'
import { api } from '../api/client'
import { toast } from '../lib/toast'
import { GitHub, CheckCircle, DeleteOutline } from '@mui/icons-material'

interface Installation {
  installation_id: string
  account_login: string
  permission_tier: 'read_only' | 'read_comment' | 'read_write'
  connected_at: string
}

interface DeviceCode {
  user_code: string
  verification_uri: string
  expires_in: number
  interval: number
}

const TIER_LABELS: Record<string, string> = {
  read_only: 'Read only',
  read_comment: 'Read + comment',
  read_write: 'Read + write (commits & PRs)',
}

const TIER_DESCRIPTIONS: Record<string, string> = {
  read_only: 'Claude can read your repos, PRs, and issues — no changes of any kind.',
  read_comment: 'Adds the ability to post PR/issue comments. No file commits.',
  read_write: 'Full access — Claude can commit files and open pull requests, same as the legacy PAT flow.',
}

type Mode = 'app' | 'device' | 'off'

/**
 * GitHubAppPanel — the "recommended" GitHub connection method.
 *
 * Hosted server (App credentials on the server): click Connect, pick repos on
 * GitHub's install screen, and GitHub sends the browser back here.
 *
 * Local install such as the Mac app (no App private key on the machine):
 * device sign-in. This shows a short code, the user approves it on github.com,
 * and the app acts with that user's own App token. No secret ships in the app.
 */
export function GitHubAppPanel() {
  const [mode, setMode] = useState<Mode>('off')
  const [loadingConfig, setLoadingConfig] = useState(true)
  const [installations, setInstallations] = useState<Installation[]>([])
  const [signedIn, setSignedIn] = useState(true)
  const [loadingStatus, setLoadingStatus] = useState(false)
  const [connecting, setConnecting] = useState(false)
  const [savingTierFor, setSavingTierFor] = useState<string | null>(null)
  const [device, setDevice] = useState<DeviceCode | null>(null)
  const [deviceMsg, setDeviceMsg] = useState('')
  const intervalRef = useRef(5)

  const enabled = mode !== 'off'
  const isDevice = mode === 'device'

  const refreshStatus = useCallback(() => {
    setLoadingStatus(true)
    ;(api as any).githubApp.status()
      .then((d: { installations: Installation[]; signed_in?: boolean }) => {
        setInstallations(d.installations || [])
        if (typeof d.signed_in === 'boolean') setSignedIn(d.signed_in)
      })
      .catch(() => setInstallations([]))
      .finally(() => setLoadingStatus(false))
  }, [])

  useEffect(() => {
    setLoadingConfig(true)
    ;(api as any).githubApp.config()
      .then((d: { enabled: boolean; mode?: Mode }) => {
        setMode(d.enabled ? (d.mode === 'device' ? 'device' : 'app') : 'off')
      })
      .catch(() => setMode('off'))
      .finally(() => setLoadingConfig(false))
  }, [])

  useEffect(() => {
    if (!enabled) return
    refreshStatus()
  }, [enabled, refreshStatus])

  // Device mode: GitHub's install page is in another window, so re-read the
  // installation list when the user comes back to the app.
  useEffect(() => {
    if (!isDevice || !signedIn) return
    const onFocus = () => refreshStatus()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [isDevice, signedIn, refreshStatus])

  // Pick up ?github_app=connected|error from the post-install redirect.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const result = params.get('github_app')
    if (!result) return
    if (result === 'connected') {
      toast.success('GitHub connected!')
      refreshStatus()
    } else if (result === 'error') {
      toast.error(`GitHub connection failed (${params.get('reason') || 'unknown reason'})`)
    }
    params.delete('github_app')
    params.delete('reason')
    const clean = window.location.pathname + (params.toString() ? `?${params}` : '')
    window.history.replaceState({}, '', clean)
  }, [refreshStatus])

  // Poll GitHub until the user approves the code (or it expires).
  useEffect(() => {
    if (!device) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      if (cancelled) return
      try {
        const r: any = await (api as any).githubApp.devicePoll()
        if (cancelled) return
        if (r.status === 'connected') {
          setDevice(null)
          setDeviceMsg('')
          setSignedIn(true)
          setInstallations(r.installations || [])
          toast.success('Signed in to GitHub')
          return
        }
        if (r.status === 'slow_down') intervalRef.current = Number(r.interval) || intervalRef.current + 5
        if (r.status === 'expired') {
          setDevice(null)
          setDeviceMsg('That code expired. Click Connect GitHub to get a new one.')
          return
        }
        if (r.status === 'denied') {
          setDevice(null)
          setDeviceMsg('GitHub sign-in was cancelled. Click Connect GitHub to try again.')
          return
        }
        if (r.status === 'error') {
          setDevice(null)
          setDeviceMsg(r.message || 'GitHub sign-in failed.')
          return
        }
      } catch (e: any) {
        if (cancelled) return
        setDevice(null)
        setDeviceMsg(e?.message || 'Could not reach GitHub.')
        return
      }
      timer = setTimeout(tick, intervalRef.current * 1000 + 500)
    }
    timer = setTimeout(tick, intervalRef.current * 1000 + 500)
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [device])

  const openExternal = (url: string) => {
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  const handleConnect = useCallback(async () => {
    setConnecting(true)
    setDeviceMsg('')
    try {
      if (isDevice) {
        const d: DeviceCode = await (api as any).githubApp.deviceStart()
        intervalRef.current = d.interval || 5
        setDevice(d)
        openExternal(d.verification_uri)
        setConnecting(false)
        return
      }
      const d: any = await (api as any).githubApp.installUrl()
      window.location.href = d.url
    } catch (e: any) {
      toast.error(e.message || 'Could not start GitHub connection')
      setConnecting(false)
    }
  }, [isDevice])

  const handleInstall = useCallback(async () => {
    try {
      const d: any = await (api as any).githubApp.installUrl()
      openExternal(d.url)
    } catch (e: any) {
      toast.error(e.message || 'Could not open GitHub')
    }
  }, [])

  const handleSignOut = useCallback(async () => {
    if (!window.confirm('Sign out of GitHub on this Mac? To fully revoke the app, also remove it at github.com/settings/applications.')) return
    try {
      await (api as any).githubApp.deviceDisconnect()
      setInstallations([])
      setSignedIn(false)
      toast.success('Signed out of GitHub')
    } catch (e: any) {
      toast.error(e.message || 'Could not sign out')
    }
  }, [])

  const handleTierChange = useCallback(async (installationId: string, tier: string) => {
    setSavingTierFor(installationId)
    try {
      await (api as any).githubApp.setTier(installationId, tier)
      setInstallations(prev => prev.map(i =>
        i.installation_id === installationId ? { ...i, permission_tier: tier as any } : i
      ))
      toast.success('Permission level updated')
    } catch (e: any) {
      toast.error(e.message || 'Could not update permission level')
    } finally {
      setSavingTierFor(null)
    }
  }, [])

  const handleDisconnect = useCallback(async (installationId: string, accountLogin: string) => {
    if (!window.confirm(`Disconnect ${accountLogin}? You can also fully revoke access from your GitHub account settings.`)) return
    try {
      await (api as any).githubApp.disconnect(installationId)
      setInstallations(prev => prev.filter(i => i.installation_id !== installationId))
      toast.success('Disconnected')
    } catch (e: any) {
      toast.error(e.message || 'Could not disconnect')
    }
  }, [])

  if (loadingConfig) {
    return <div className="text-sm text-gray-400 p-4">Checking GitHub App availability…</div>
  }

  if (!enabled) {
    // Neither App credentials nor device sign-in is available here — hide the
    // option entirely rather than showing a broken button. The personal access
    // token section below is unaffected either way.
    return null
  }

  const connectButton = (label: string, busyLabel: string) => (
    <button
      onClick={handleConnect}
      disabled={connecting}
      className="flex items-center gap-2 px-4 py-2 rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-sm font-medium text-white transition-colors"
    >
      <GitHub fontSize="small" />
      {connecting ? busyLabel : label}
    </button>
  )

  const deviceCodeCard = device && (
    <div className="space-y-3 rounded-md border border-emerald-700/50 bg-emerald-900/10 p-3">
      <div className="text-xs text-gray-300">
        GitHub opened in your browser. Enter this code there and approve:
      </div>
      <div className="flex items-center gap-3 flex-wrap">
        <code className="text-lg tracking-widest font-mono text-emerald-300 bg-gray-900/60 border border-gray-700 rounded px-3 py-1.5 select-all">
          {device.user_code}
        </code>
        <button
          onClick={() => { navigator.clipboard?.writeText(device.user_code); toast.success('Code copied') }}
          className="text-xs text-emerald-400 hover:text-emerald-300"
        >
          Copy code
        </button>
        <button
          onClick={() => openExternal(device.verification_uri)}
          className="text-xs text-emerald-400 hover:text-emerald-300"
        >
          Open GitHub again
        </button>
        <button
          onClick={() => { setDevice(null); setDeviceMsg('') }}
          className="text-xs text-gray-400 hover:text-gray-200"
        >
          Cancel
        </button>
      </div>
      <div className="text-[11px] text-gray-500">Waiting for you to approve on GitHub…</div>
    </div>
  )

  return (
    <div className="rounded-lg border border-gray-700 bg-gray-800/50 p-4 space-y-4">
      <div className="flex items-center gap-2">
        <GitHub className="text-gray-300" fontSize="small" />
        <h3 className="text-sm font-semibold text-gray-200">GitHub App (recommended)</h3>
        <span className="text-xs px-2 py-0.5 rounded-full bg-emerald-900/40 text-emerald-300 border border-emerald-700/50">
          More secure
        </span>
      </div>
      <p className="text-xs text-gray-400">
        {isDevice
          ? 'Sign in with a short code, then choose which repos to share on GitHub’s own screen. No token to copy or paste.'
          : 'No tokens or keys to copy or paste. Click Connect, choose which repos to share on GitHub\'s own screen, and you\'re done — GitHub handles the login for you.'}
      </p>

      {deviceMsg && !device && (
        <div className="text-xs px-3 py-2 rounded text-amber-200 bg-amber-500/10 border border-amber-800">{deviceMsg}</div>
      )}

      {deviceCodeCard}

      {device ? null : loadingStatus && installations.length === 0 ? (
        <div className="text-xs text-gray-500">Loading connections…</div>
      ) : isDevice && !signedIn ? (
        <div className="space-y-3">
          <ol className="text-xs text-gray-400 space-y-1 list-decimal list-inside">
            <li>Click "Connect GitHub" below — GitHub opens in your browser</li>
            <li>Enter the code shown here and approve</li>
            <li>Choose which accounts and repos the app may use</li>
          </ol>
          {connectButton('Connect GitHub', 'Starting…')}
          <p className="text-xs text-gray-500">
            Starts out read-only — Claude can look at your code but can't change anything
            until you turn on write access below.
          </p>
        </div>
      ) : isDevice && installations.length === 0 ? (
        <div className="space-y-3">
          <div className="flex items-center gap-2 text-xs text-emerald-300">
            <CheckCircle fontSize="small" /> Signed in to GitHub
          </div>
          <p className="text-xs text-gray-400">
            Now install the app on the account or organization you want to use, and pick its repositories.
            When you return here the list updates by itself.
          </p>
          <div className="flex items-center gap-4 flex-wrap">
            <button
              onClick={handleInstall}
              className="flex items-center gap-2 px-4 py-2 rounded-md bg-emerald-600 hover:bg-emerald-500 text-sm font-medium text-white transition-colors"
            >
              <GitHub fontSize="small" />
              Install on GitHub
            </button>
            <button onClick={refreshStatus} className="text-xs text-emerald-400 hover:text-emerald-300">
              I've installed it — refresh
            </button>
            <button onClick={handleSignOut} className="text-xs text-gray-400 hover:text-gray-200">
              Sign out
            </button>
          </div>
        </div>
      ) : installations.length === 0 ? (
        <div className="space-y-3">
          <ol className="text-xs text-gray-400 space-y-1 list-decimal list-inside">
            <li>Click "Connect GitHub" below</li>
            <li>Sign in to GitHub if asked, then pick the repos to share</li>
            <li>You'll land back here, fully connected — nothing else to configure</li>
          </ol>
          {connectButton('Connect GitHub', 'Redirecting to GitHub…')}
          <p className="text-xs text-gray-500">
            Starts out read-only — Claude can look at your code but can't change anything
            until you turn on write access below.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {installations.map(inst => (
            <div key={inst.installation_id} className="flex items-center justify-between gap-3 rounded-md border border-gray-700 bg-gray-900/40 p-3">
              <div className="flex items-center gap-2 min-w-0">
                <CheckCircle className="text-emerald-400 shrink-0" fontSize="small" />
                <div className="min-w-0">
                  <div className="text-sm text-gray-200 truncate">{inst.account_login}</div>
                  <div className="text-xs text-gray-500">Connected {new Date(inst.connected_at).toLocaleDateString()}</div>
                </div>
              </div>
              <div className="flex flex-col items-end gap-1 shrink-0">
                <div className="flex items-center gap-2">
                  <select
                    value={inst.permission_tier}
                    disabled={savingTierFor === inst.installation_id}
                    onChange={e => handleTierChange(inst.installation_id, e.target.value)}
                    title={TIER_DESCRIPTIONS[inst.permission_tier]}
                    className="text-xs bg-gray-800 border border-gray-600 rounded px-2 py-1 text-gray-200"
                  >
                    <option value="read_only">{TIER_LABELS.read_only}</option>
                    <option value="read_comment">{TIER_LABELS.read_comment}</option>
                    <option value="read_write">{TIER_LABELS.read_write}</option>
                  </select>
                  {isDevice ? (
                    <button
                      onClick={() => openExternal(`https://github.com/settings/installations/${inst.installation_id}`)}
                      title="Choose repositories on GitHub"
                      className="text-xs text-emerald-400 hover:text-emerald-300 whitespace-nowrap"
                    >
                      Repos…
                    </button>
                  ) : (
                    <button
                      onClick={() => handleDisconnect(inst.installation_id, inst.account_login)}
                      title="Disconnect"
                      className="p-1.5 rounded text-gray-400 hover:text-red-400 hover:bg-red-900/20 transition-colors"
                    >
                      <DeleteOutline fontSize="small" />
                    </button>
                  )}
                </div>
                <div className="text-[11px] text-gray-500 max-w-[220px] text-right">
                  {TIER_DESCRIPTIONS[inst.permission_tier]}
                </div>
              </div>
            </div>
          ))}
          <div className="flex items-center gap-4 flex-wrap">
            <button
              onClick={isDevice ? handleInstall : handleConnect}
              disabled={connecting}
              className="text-xs text-emerald-400 hover:text-emerald-300"
            >
              + Connect another account/org
            </button>
            {isDevice && (
              <>
                <button onClick={refreshStatus} className="text-xs text-gray-400 hover:text-gray-200">
                  Refresh
                </button>
                <button onClick={handleSignOut} className="text-xs text-gray-400 hover:text-gray-200">
                  Sign out
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
