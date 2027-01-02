import React, { useState, useEffect, useRef, useCallback } from 'react'
import { useAppStore } from '../stores/appStore'
import { api } from '../api/client'
import { toast } from '../lib/toast'
import { AdminUsersPanel } from './AdminUsersPanel'
import { GitHubAppPanel } from './GitHubAppPanel'
import { WriteAccessStatus } from './WriteAccessStatus'
import { useAuthStore } from '../stores/authStore'
import { useThemeStore } from '../stores/themeStore'
import { clientLog } from '../lib/clientLog'
import { saveBlob } from '../lib/saveBlob'
import { debugLogQuery, downloadDebugLog } from '../lib/debugLogExport'
import { effortOptions } from '../lib/effortOptions'
import { isOfflineSettings } from '../lib/offlineMode'
import { contextNeedsConfirm, contextOptions, contextPickerModel, shownContext } from '../lib/offlineContext'
import { missingModelNote } from '../lib/modelAvailability'
import { etaMinutes, etaText, pushSample, type EtaSample } from '../lib/indexEta'
import { AwsConnectModal, shortAwsCli } from './AwsConnectModal'
import { McpPanel } from './McpPanel'
import { RepositoryManager } from './Repositories'
import { ProcessSettingsSection } from './ProcessSettingsSection'
import { HealModelsHelp } from './HealModelsHelp'
import MenuItem from '@mui/material/MenuItem'
import MuiSelect from '@mui/material/Select'
import { AttachMoney, BugReport, CheckCircle, ChevronRight, Close, Code, Computer, DarkMode, ErrorOutline, FactCheck, FolderOpen, GitHub, Group, InfoOutlined, Language, LightMode, Lock, Memory, Menu, OpenInNew, Psychology, Terminal, Tune, Visibility, VisibilityOff, VpnKey } from '@mui/icons-material';

type Tab = 'api' | 'models' | 'workspace' | 'editor' | 'users' | 'github' | 'vercel' | 'aws' | 'railway' | 'mcp' | 'security' | 'debug'

const TABS: { id: Tab; icon: React.ReactNode; label: string }[] = [
  { id: 'api',       icon: <VpnKey sx={{ fontSize: 14 }} />,       label: 'API Keys' },
  { id: 'models',    icon: <Psychology sx={{ fontSize: 14 }} />,      label: 'Models' },
  { id: 'github',    icon: <GitHub sx={{ fontSize: 14 }} />,     label: 'GitHub' },
  { id: 'vercel',    icon: <span style={{ fontSize: 12, fontWeight: 'bold' }}>▲</span>,     label: 'Vercel' },
  { id: 'aws',       icon: <span style={{ fontSize: 11, fontWeight: 'bold' }}>aws</span>, label: 'AWS' },
  { id: 'railway',   icon: <span style={{ fontSize: 13, fontWeight: 'bold', color: '#dc2626' }}>⬡</span>,  label: 'Railway' },
  { id: 'mcp',       icon: <span style={{ fontSize: 11, fontWeight: 'bold' }}>mcp</span>, label: 'MCP' },
  { id: 'workspace', icon: <FolderOpen sx={{ fontSize: 14 }} />, label: 'Repositories' },
  { id: 'editor',    icon: <Code sx={{ fontSize: 14 }} />,       label: 'Editor' },
  { id: 'users',     icon: <Group sx={{ fontSize: 14 }} />,      label: 'Users' },
  { id: 'security',  icon: <Lock sx={{ fontSize: 14 }} />,       label: 'Security' },
  { id: 'debug',     icon: <BugReport sx={{ fontSize: 14 }} />,   label: 'Debug Logs' },
]

const SETTINGS_GROUPS: { label: string; tabs: Tab[] }[] = [
  { label: 'Workspace', tabs: ['models', 'workspace', 'editor'] },
  { label: 'Connections', tabs: ['api', 'github', 'vercel', 'aws', 'railway', 'mcp'] },
  { label: 'Administration', tabs: ['users', 'security', 'debug'] },
]

const modelCard = 'min-w-0 rounded-xl border border-border bg-overlay/55 px-4 py-3.5'
const modelRow = 'mt-2 flex flex-row-reverse items-start justify-between gap-3 border-t border-border/70 pt-2.5 [&>div]:min-w-0'
const modelSwitch = 'mt-0.5 h-5 w-9 shrink-0 appearance-none rounded-full border border-border bg-surface bg-[radial-gradient(circle_at_9px_center,rgb(var(--c-muted))_6px,transparent_6.5px)] checked:border-accent checked:bg-accent checked:bg-[radial-gradient(circle_at_calc(100%-9px)_center,rgb(var(--c-base))_6px,transparent_6.5px)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent forced-colors:appearance-auto'

export function SettingsModal() {
  const { settingsOpen, setSettingsOpen, settings, setSettings, settingsInitialTab, setSettingsInitialTab } = useAppStore()
  const { user } = useAuthStore()
  const [tab, setTab] = useState<Tab>('api')
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const mobileNavButton = useRef<HTMLButtonElement>(null)
  useEffect(() => { setMobileNavOpen(false) }, [settingsOpen, tab])
  useEffect(() => {
    if (settingsOpen && settingsInitialTab) {
      setTab(settingsInitialTab as Tab)
      setSettingsInitialTab(null)
    }
  }, [settingsOpen, settingsInitialTab, setSettingsInitialTab])
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [verifying, setVerifying] = useState(false)
  const [keyStatus, setKeyStatus] = useState<'idle' | 'ok' | 'error'>('idle')
  const [keyMessage, setKeyMessage] = useState('')
  const [anthropicKey, setAnthropicKey] = useState('')
  const [showAnthropicKey, setShowAnthropicKey] = useState(false)
  const [anthropicVerifying, setAnthropicVerifying] = useState(false)
  const [anthropicStatus, setAnthropicStatus] = useState<'idle' | 'ok' | 'error'>('idle')
  const [anthropicMessage, setAnthropicMessage] = useState('')
  const [geminiKey, setGeminiKey] = useState('')
  const [showGeminiKey, setShowGeminiKey] = useState(false)
  const [geminiVerifying, setGeminiVerifying] = useState(false)
  const [geminiStatus, setGeminiStatus] = useState<'idle' | 'ok' | 'error'>('idle')
  const [geminiMessage, setGeminiMessage] = useState('')
  const [geminiConnected, setGeminiConnected] = useState(false)
  // xAI Grok key state — same per-provider hook set the OpenAI/Anthropic
  // sections use (there is no shared key-input abstraction in this file).
  const [grokKey, setGrokKey] = useState('')
  const [showGrokKey, setShowGrokKey] = useState(false)
  const [grokVerifying, setGrokVerifying] = useState(false)
  const [grokStatus, setGrokStatus] = useState<'idle' | 'ok' | 'error'>('idle')
  const [grokMessage, setGrokMessage] = useState('')
  const [grokConnected, setGrokConnected] = useState(false)
  const [githubPat, setGithubPat] = useState('')
  const [vercelToken, setVercelToken] = useState('')
  const [vercelConnecting, setVercelConnecting] = useState(false)
  const [vercelStatus, setVercelStatus] = useState<any>(null)
  const [vercelStatusMsg, setVercelStatusMsg] = useState('')
  const [awsStatus, setAwsStatus] = useState<any>(null)
  const [awsConnectOpen, setAwsConnectOpen] = useState(false)
  const [railwayToken, setRailwayToken] = useState('')
  const [railwayConnecting, setRailwayConnecting] = useState(false)
  const [railwayStatus, setRailwayStatus] = useState<any>(null)
  const [railwayStatusMsg, setRailwayStatusMsg] = useState('')
  const [showGithubPat, setShowGithubPat] = useState(false)
  const [githubConnecting, setGithubConnecting] = useState(false)
  const [githubStatus, setGithubStatus] = useState<any>(null)
  const [githubStatusMsg, setGithubStatusMsg] = useState('')
  const [githubAppEnabled, setGithubAppEnabled] = useState(false)
  const [githubReadinessKey, setGithubReadinessKey] = useState(0)
  // models now comes from the shared appStore (see stores/appStore.ts) so
  // that verifying a key here also updates ChatPanel's inline model picker
  // immediately, without needing a page reload.
  const { availableModels: models, refreshModels } = useAppStore()
  const [budgetDrafts, setBudgetDrafts] = useState<Record<string, string>>({})
  const [budgetError, setBudgetError] = useState('')
  useEffect(() => { setBudgetDrafts({}); setBudgetError('') }, [settingsOpen])
  const [browsingDir, setBrowsingDir] = useState(false)
  const [ollamaCatalog, setOllamaCatalog] = useState<{
    reachable: boolean
    base_url: string
    detail?: string
    system_ram_gb: number | null
    models: {
      id: string
      label: string
      description: string
      uncensored: boolean
      large: boolean
      min_ram_gb: number
      tools: boolean
      size_gb: number
      installed: boolean
      aliases?: string[]
      max_ctx?: number
      ctx_min?: number
      ctx_safe_max?: number
    }[]
  } | null>(null)
  const [pulls, setPulls] = useState<Record<string, { pct: number; status: string }>>({})
  const [pullError, setPullError] = useState('')
  const pullAbortRef = useRef<Record<string, AbortController>>({})

  // Security tab — change password
  const [pwCurrent, setPwCurrent]         = useState('')
  const [pwNew, setPwNew]                 = useState('')
  const [pwConfirm, setPwConfirm]         = useState('')
  const [showPwCurrent, setShowPwCurrent] = useState(false)
  const [showPwNew, setShowPwNew]         = useState(false)
  const [showPwConfirm, setShowPwConfirm] = useState(false)
  const [pwSaving, setPwSaving]           = useState(false)
  const [pwResult, setPwResult]           = useState<{ ok: boolean; msg: string } | null>(null)
  const [form, setForm] = useState({
    architect_model: 'claude-sonnet-4-6',
    surgeon_model: 'claude-sonnet-4-6',
    confidence_threshold: 7,
    temperature_architect: 0.3,
    temperature_surgeon: 0.1,
    auto_backup: true,
    font_size: 14,
    workspace_path: '',
    ollama_enabled: false,
    ollama_base_url: 'http://localhost:11434',
    ollama_model: 'qwen2.5-coder:7b',
    // Claude native web-search — global default for Ask/Plan (see
    // services/claude_web_search.py). Edit/Agent mode has its own separate,
    // per-message "Research" checkbox in the chat composer, so this toggle
    // is scoped to "on by default for Ask/Plan" only.
    web_search_enabled: true,
    git_agent_tools: true,
    local_agent_tools: true,
    qa_enabled: true,
    qa_auto_fix_rounds: 1,
    qa_diff_first: true,
    reasoning_effort: '',
    offline_thinking: '',
    offline_context_window: 0,
  })
  const [ctxConfirmed, setCtxConfirmed] = useState(false)
  const [ctxError, setCtxError] = useState('')
  // The context picker exists only while offline mode shows a model that has one.
  const ctxModel = form.ollama_enabled ? contextPickerModel(ollamaCatalog?.models, form) : undefined
  const savedCtx = settings?.offline_context_window ?? 0
  const ctxChanged = !!ctxModel && form.offline_context_window !== savedCtx
  const ctxNeedsConfirm = contextNeedsConfirm(form.offline_context_window, savedCtx, ctxModel)
  const [localRules, setLocalRules] = useState<string[]>([])
  const [localHelper, setLocalHelper] = useState<boolean | null>(null)

  const { theme, setTheme } = useThemeStore()

  const ollamaSettingsDirty =
    form.ollama_enabled !== (settings as any)?.ollama_enabled ||
    form.ollama_base_url !== ((settings as any)?.ollama_base_url || 'http://localhost:11434')

  const fetchOllamaCatalog = useCallback(async () => {
    if (!form.ollama_enabled || settings?.is_hosted) return
    try {
      const cat = await api.settings.ollamaCatalog(form.ollama_base_url)
      setOllamaCatalog(cat)
    } catch {
      setOllamaCatalog(null)
    }
  }, [form.ollama_enabled, form.ollama_base_url, settings?.is_hosted])

  useEffect(() => {
    if (tab !== 'models' || !form.ollama_enabled || settings?.is_hosted) return
    const t = window.setTimeout(() => {
      fetchOllamaCatalog()
    }, 500)
    return () => window.clearTimeout(t)
  }, [tab, form.ollama_enabled, form.ollama_base_url, settings?.is_hosted, fetchOllamaCatalog])

  useEffect(() => {
    if (!settingsOpen) {
      Object.values(pullAbortRef.current).forEach((c) => c.abort())
      pullAbortRef.current = {}
    }
    return () => {
      Object.values(pullAbortRef.current).forEach((c) => c.abort())
      pullAbortRef.current = {}
    }
  }, [settingsOpen])

  const startOllamaPull = async (modelId: string) => {
    setPullError('')
    const ac = new AbortController()
    pullAbortRef.current[modelId] = ac
    const layerProgress: Record<string, { total: number; completed: number }> = {}
    setPulls((p) => ({ ...p, [modelId]: { pct: 0, status: 'Starting…' } }))
    try {
      await api.settings.ollamaPull(
        modelId,
        form.ollama_base_url,
        (evt) => {
          if (evt.digest && evt.total != null && evt.completed != null) {
            layerProgress[evt.digest] = { total: evt.total, completed: evt.completed }
            const layers = Object.values(layerProgress)
            const main = layers.reduce(
              (best, cur) => (cur.total > best.total ? cur : best),
              { total: 0, completed: 0 },
            )
            const pct = main.total > 0 ? Math.round((100 * main.completed) / main.total) : 0
            setPulls((p) => ({
              ...p,
              [modelId]: { pct: evt.status === 'success' ? 100 : pct, status: evt.status },
            }))
          } else {
            setPulls((p) => ({
              ...p,
              [modelId]: {
                pct: evt.status === 'success' ? 100 : p[modelId]?.pct ?? 0,
                status: evt.status,
              },
            }))
          }
        },
        ac.signal,
      )
      await fetchOllamaCatalog()
      await refreshModels()
    } catch (e: any) {
      if (e?.name !== 'AbortError') {
        setPullError(e?.message || String(e))
      }
    } finally {
      delete pullAbortRef.current[modelId]
      setPulls((p) => {
        const next = { ...p }
        delete next[modelId]
        return next
      })
    }
  }

  // Each of these calls an outside service. Offline they wait for the button.
  const checkConnections = useCallback(() => {
    try { (api as any).github.status().then((s: any) => setGithubStatus(s)).catch(() => {}) } catch(_) {}
    try { (api as any).vercel.status().then((s: any) => setVercelStatus(s)).catch(() => {}) } catch(_) {}
    try { api.aws.status().then((s) => setAwsStatus(s)).catch(() => {}) } catch(_) {}
    try { (api as any).railway.status().then((s: any) => setRailwayStatus(s)).catch(() => {}) } catch(_) {}
    try { api.settings.geminiStatus().then((s: any) => setGeminiConnected(s?.connected || false)).catch(() => {}) } catch(_) {}
    // /settings/grok-status returns both `configured` and `connected` (the
    // Gemini endpoint only returns `configured`, which is why the line above
    // can never light up) — read either so the indicator actually works.
    try {
      api.settings.grokStatus()
        .then((s: any) => {
          const on = !!(s?.configured || s?.connected)
          setGrokConnected(on)
          clientLog('grok_status_loaded', { configured: on })
        })
        .catch((e: any) => { clientLog('grok_status_failed', { error: String(e?.message || e).slice(0, 200) }) })
    } catch (_) {
      clientLog('grok_status_threw', {})
    }
  }, [])

  useEffect(() => {
    // Wait for settings: until then it is not known whether checks may run.
    if (!settings) return
    setForm({
      architect_model: settings.architect_model,
      surgeon_model: settings.surgeon_model,
      confidence_threshold: settings.confidence_threshold,
      temperature_architect: settings.temperature_architect,
      temperature_surgeon: settings.temperature_surgeon,
      auto_backup: settings.auto_backup,
      font_size: settings.font_size,
      workspace_path: settings.workspace_path,
      ollama_enabled: (settings as any).ollama_enabled || false,
      ollama_base_url: (settings as any).ollama_base_url || 'http://localhost:11434',
      ollama_model: (settings as any).ollama_model || 'qwen2.5-coder:7b',
      web_search_enabled: (settings as any).web_search_enabled !== false,
      git_agent_tools: (settings as any).git_agent_tools !== false,
      local_agent_tools: (settings as any).local_agent_tools !== false,
      qa_enabled: (settings as any).qa_enabled !== false,
      qa_auto_fix_rounds: Number((settings as any).qa_auto_fix_rounds ?? 1),
      qa_diff_first: (settings as any).qa_diff_first !== false,
      reasoning_effort: (settings as any).reasoning_effort || '',
      offline_thinking: settings.offline_thinking || '',
      offline_context_window: settings.offline_context_window ?? 0,
    })
    setCtxError('')
    setCtxConfirmed(false)
    api.settings.localAgent().then((s) => {
      setLocalHelper(!!s.helper)
      setLocalRules(s.rules || [])
    }).catch(() => {})
    refreshModels()
    try { (api as any).githubApp.config().then((d: { enabled?: boolean }) => setGithubAppEnabled(!!d?.enabled)).catch(() => setGithubAppEnabled(false)) } catch(_) {}
    if (!isOfflineSettings(settings)) checkConnections()
  }, [settings, settingsOpen])

  const handleVerifyGrokKey = async () => {
    if (!grokKey.trim()) {
      clientLog('grok_key_verify_skipped_empty', {})
      return
    }
    setGrokVerifying(true)
    setGrokStatus('idle')
    setGrokMessage('')
    clientLog('grok_key_verify_started', { keyLength: grokKey.trim().length })
    try {
      const res: any = await api.settings.verifyGrokKey(grokKey.trim())
      setGrokStatus('ok')
      setGrokMessage(res?.message || 'xAI Grok API key verified!')
      setGrokConnected(true)
      setGrokKey('')
      clientLog('grok_key_verify_ok', {})
      refreshModels()
      toast.success('Grok key saved', 'Grok 4.5 is now available in the model picker')
    } catch (e: any) {
      setGrokStatus('error')
      setGrokMessage(e?.message || 'Invalid xAI Grok API key')
      clientLog('grok_key_verify_failed', { error: String(e?.message || e).slice(0, 200) })
      toast.error('Grok key failed', e?.message || 'Invalid xAI Grok API key')
    } finally {
      setGrokVerifying(false)
      clientLog('grok_key_verify_finished', {})
    }
  }

  const handleVerifyGeminiKey = async () => {
    if (!geminiKey.trim()) return
    setGeminiVerifying(true)
    setGeminiStatus('idle')
    setGeminiMessage('')
    try {
      const res: any = await api.settings.verifyGeminiKey(geminiKey.trim())
      setGeminiStatus('ok')
      setGeminiMessage(res.message || 'Gemini API key verified!')
      setGeminiConnected(true)
      setGeminiKey('')
      clientLog('gemini_key_verify_ok', {})
      refreshModels()
    } catch (e: any) {
      setGeminiStatus('error')
      setGeminiMessage(e.message || 'Invalid Gemini API key')
    } finally {
      setGeminiVerifying(false)
    }
  }

  const handleConnectVercel = async () => {
    if (!vercelToken.trim()) return
    setVercelConnecting(true)
    try {
      const res: any = await (api as any).vercel.connect(vercelToken.trim())
      setVercelStatus({ connected: true, username: res.username, email: res.email, avatar_url: res.avatar_url })
      setVercelStatusMsg('Connected successfully!')
    } catch (e: any) {
      setVercelStatusMsg(e.message || 'Connection failed')
    } finally {
      setVercelConnecting(false)
    }
  }

  const handleDisconnectVercel = async () => {
    try {
      await (api as any).vercel.disconnect()
      setVercelStatus({ connected: false })
      setVercelStatusMsg('Disconnected')
    } catch (e: any) {
      setVercelStatusMsg(e.message || 'Failed to disconnect')
    }
  }

  const handleConnectRailway = async () => {
    if (!railwayToken.trim()) return
    setRailwayConnecting(true)
    try {
      const res: any = await (api as any).railway.connect(railwayToken.trim())
      setRailwayStatus({ connected: true, name: res.name, email: res.email })
      setRailwayStatusMsg('Connected successfully!')
    } catch (e: any) {
      setRailwayStatusMsg(e.message || 'Connection failed')
    } finally {
      setRailwayConnecting(false)
    }
  }

  const handleDisconnectRailway = async () => {
    try {
      await (api as any).railway.disconnect()
      setRailwayStatus({ connected: false })
      setRailwayStatusMsg('Disconnected')
    } catch (e: any) {
      setRailwayStatusMsg(e.message || 'Failed to disconnect')
    }
  }

  const handleConnectGithub = async () => {
    if (!githubPat.trim()) return
    setGithubConnecting(true)
    setGithubStatusMsg('')
    try {
      const res: any = await (api as any).github.connect(githubPat.trim())
      setGithubStatus({ connected: true, username: res.username, avatar_url: res.avatar_url })
      setGithubStatusMsg('Connected successfully!')
      setGithubPat('')
      setGithubReadinessKey(k => k + 1)
    } catch (e: any) {
      setGithubStatusMsg(e.message || 'Connection failed')
    } finally {
      setGithubConnecting(false)
    }
  }

  const handleDisconnectGithub = async () => {
    try {
      await (api as any).github.disconnect()
      setGithubStatus({ connected: false })
      setGithubStatusMsg('Disconnected')
      setGithubReadinessKey(k => k + 1)
    } catch (e: any) {
      setGithubStatusMsg(e.message || 'Failed to disconnect')
    }
  }

  const handleBrowseDirectory = async () => {
    setBrowsingDir(true)
    try {
      const res: any = await api.settings.browseDirectory()
      if (res?.path) {
        setForm((s) => ({ ...s, workspace_path: res.path }))
        toast.success('Folder selected', res.path)
      }
    } catch (e: any) {
      if (e?.status === 501) {
        toast.info('Folder picker unavailable', e.message || 'Run ./docker-rebuild-local.sh on macOS to install the folder helper, or type the path.')
      } else {
        toast.error('Could not open folder picker', e.message || 'Please type the path manually')
      }
    } finally {
      setBrowsingDir(false)
    }
  }

  if (!settingsOpen) return null

  const handleVerifyKey = async () => {
    if (!apiKey.trim()) return
    setVerifying(true); setKeyStatus('idle')
    try {
      await api.settings.verifyKey(apiKey.trim())
      setKeyStatus('ok'); setKeyMessage('API key verified and saved!')
      const updated = await api.settings.get()
      setSettings(updated)
      clientLog('openai_key_verify_ok', {})
      refreshModels()
      toast.success('API key saved', 'OpenAI key verified successfully')
    } catch (e: any) {
      setKeyStatus('error'); setKeyMessage(e.message)
      toast.error('Key verification failed', e.message)
    }
    setVerifying(false)
  }

  const handleVerifyAnthropicKey = async () => {
    if (!anthropicKey.trim()) return
    setAnthropicVerifying(true); setAnthropicStatus('idle')
    try {
      await api.settings.verifyAnthropicKey(anthropicKey.trim())
      setAnthropicStatus('ok'); setAnthropicMessage('Anthropic key verified and saved!')
      const updated = await api.settings.get()
      setSettings(updated)
      clientLog('anthropic_key_verify_ok', {})
      refreshModels()
      toast.success('Anthropic key saved', 'Claude models now available')
    } catch (e: any) {
      setAnthropicStatus('error'); setAnthropicMessage(e.message)
      toast.error('Anthropic key failed', e.message)
    }
    setAnthropicVerifying(false)
  }

  const handleSave = async () => {
    setBudgetError('')
    setCtxError('')
    if (ctxNeedsConfirm && !ctxConfirmed) {
      setTab('models')
      setCtxError('Confirm the larger context window before saving.')
      return
    }
    const budgetUpdates: Record<string, number | null> = {}
    for (const [id, text] of Object.entries(budgetDrafts)) {
      const value = text === '' ? null : Number(text)
      if (value === (settings?.context_budgets?.[id] ?? null)) continue
      const model = models.find((m) => m.id === id)
      const bounds = model?.context_budget
      if (!bounds || (value !== null && (!/^\d+$/.test(text) || value < bounds.app_minimum || value > bounds.model_maximum))) {
        setTab('models')
        setBudgetError(bounds
          ? `${model?.name ?? id}: enter ${bounds.app_minimum.toLocaleString()}–${bounds.model_maximum.toLocaleString()} whole tokens, or use the model maximum.`
          : `Context budget is unavailable for ${id}.`)
        return
      }
      budgetUpdates[id] = value
    }
    try {
      if (apiKey.trim()) {
        setVerifying(true)
        try {
          await api.settings.verifyKey(apiKey.trim())
          setKeyStatus('ok')
          setKeyMessage('API key verified and saved!')
        } catch (e: any) {
          setVerifying(false)
          setKeyStatus('error')
          setKeyMessage(e.message)
          toast.error('API key invalid', e.message)
          return
        }
        setVerifying(false)
      }
      if (anthropicKey.trim()) {
        try {
          await api.settings.verifyAnthropicKey(anthropicKey.trim())
          setAnthropicStatus('ok')
        } catch (e: any) {
          setAnthropicStatus('error')
          setAnthropicMessage(e.message)
          toast.error('Anthropic key invalid', e.message)
          return
        }
      }
      const payload: Record<string, unknown> = Object.keys(budgetUpdates).length
        ? { ...form, context_budget_updates: budgetUpdates }
        : { ...form }
      if (!ctxChanged) delete payload.offline_context_window
      if (ctxNeedsConfirm) payload.offline_context_window_confirmed = true
      await api.settings.update(payload)
      const updated = await api.settings.get()
      setSettings(updated)
      if (apiKey.trim() || anthropicKey.trim()) {
        clientLog('settings_save_key_verified_refreshing_models', {})
        refreshModels()
      }
      setSettingsOpen(false)
      toast.success('Settings saved')
    } catch (e: any) {
      if (Object.keys(budgetUpdates).length) {
        setTab('models')
        setBudgetError(e?.message || 'Please try saving your settings again.')
      }
      if (ctxChanged) {
        setTab('models')
        setCtxError(e?.message || 'Please try saving your settings again.')
      }
      toast.error('Save failed', e.message)
    }
  }

  const upd = (k: string) => (v: any) => setForm((s) => ({ ...s, [k]: v }))

  const pwStrength = (pw: string): number => {
    if (!pw) return 0
    let score = 0
    if (pw.length >= 8)                    score++
    if (/[A-Z]/.test(pw))                  score++
    if (/[a-z]/.test(pw) && /[0-9]/.test(pw)) score++
    if (/[^A-Za-z0-9]/.test(pw))           score++
    return score
  }
  const pwStrengthLabel = ['', 'Weak', 'Fair', 'Good', 'Strong']
  const pwStrengthColor = ['', 'bg-red-500', 'bg-yellow-400', 'bg-green-400', 'bg-emerald-500']
  const pwStrengthText  = ['', 'text-red-400', 'text-yellow-400', 'text-green-400', 'text-emerald-400']

  const handleChangePassword = async () => {
    setPwResult(null)
    if (!pwCurrent || !pwNew || !pwConfirm) {
      setPwResult({ ok: false, msg: 'All three fields are required' })
      return
    }
    setPwSaving(true)
    try {
      await (api as any).auth.changePassword(pwCurrent, pwNew, pwConfirm)
      setPwResult({ ok: true, msg: 'Password updated successfully' })
      setPwCurrent(''); setPwNew(''); setPwConfirm('')
    } catch (err: any) {
      const detail = err?.detail || err?.message || 'Something went wrong — please try again'
      setPwResult({ ok: false, msg: detail })
    } finally {
      setPwSaving(false)
    }
  }

  return (
    <div
      className="fixed inset-0 bg-black/70 z-[100] flex items-center justify-center backdrop-blur-sm"
      onClick={() => setSettingsOpen(false)}
    >
      <div
        className="bg-surface border border-border rounded-2xl flex flex-col shadow-modal animate-slide-up
          w-[900px] max-w-[calc(100%_-_2rem)] h-[min(810px,90dvh)]
          max-sm:w-full max-sm:max-w-none max-sm:h-[100dvh] max-sm:rounded-none max-sm:border-0"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (e.key === 'Escape' && mobileNavOpen && mobileNavButton.current?.offsetParent) {
            e.stopPropagation()
            setMobileNavOpen(false)
            mobileNavButton.current.focus()
          }
        }}
      >
        {/* Header */}
        <div className="flex items-center justify-between gap-2 px-5 max-sm:px-3 py-3 border-b border-border flex-shrink-0">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="hidden sm:grid size-9 shrink-0 place-items-center rounded-lg border border-accent/30 bg-accent/10 text-accent"><Tune sx={{ fontSize: 17 }} /></span>
            <div className="min-w-0">
              <div className="text-base font-bold text-ink">Settings</div>
              <div className="text-xs text-muted mt-0.5">All data stored locally — nothing leaves your machine</div>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <button type="button" className="btn-ghost border border-border sm:hidden" ref={mobileNavButton}
              aria-controls="settings-category-nav" aria-expanded={mobileNavOpen} onClick={() => setMobileNavOpen(!mobileNavOpen)}>
              <Menu sx={{ fontSize: 15 }} /> Menu
            </button>
            <button type="button" onClick={() => setSettingsOpen(false)} className="btn-icon focus-visible:ring-2 focus-visible:ring-accent" aria-label="Close Settings"><Close sx={{ fontSize: 18 }} /></button>
          </div>
        </div>

        <div className="relative flex flex-1 min-h-0 overflow-hidden">
          {/* Left tabs */}
          {mobileNavOpen && <div className="absolute inset-0 z-10 bg-black/35 sm:hidden" onClick={() => setMobileNavOpen(false)} />}
          <nav id="settings-category-nav" aria-label="Settings categories"
            className={`w-[172px] sm:flex flex-shrink-0 flex-col gap-4 overflow-y-auto overscroll-contain border-r border-border bg-base/40 px-2.5 py-4
              max-sm:absolute max-sm:inset-y-0 max-sm:left-0 max-sm:z-20 max-sm:w-[min(238px,85%)] max-sm:bg-surface max-sm:shadow-xl ${mobileNavOpen ? 'flex' : 'hidden'}`}>
            {SETTINGS_GROUPS.map(({ label: group, tabs }) => (
              <div key={group} role="group" aria-label={group}>
                <div className="px-2 pb-1 text-[10px] font-bold uppercase tracking-widest text-muted" aria-hidden="true">{group}</div>
                <ul className="space-y-0.5">
                  {tabs.map(id => TABS.find(item => item.id === id)!).filter(({ id }) => id !== 'debug' || user?.is_admin).map(({ id, icon, label }) => (
                    <li key={id}>
                      <button type="button" onClick={() => {
                        setTab(id)
                        setMobileNavOpen(false)
                        if (mobileNavButton.current?.offsetParent) mobileNavButton.current.focus()
                      }} aria-current={tab === id ? 'page' : undefined}
                        className={`flex min-h-8 w-full items-center gap-2 rounded-md border py-1.5 pl-2 pr-1.5 text-left text-[13px] focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent
                          ${tab === id ? 'border-accent/35 border-l-2 border-l-accent bg-accent/15 font-semibold text-ink' : 'border-transparent text-muted hover:bg-overlay hover:text-ink'}`}>
                        <span className={`grid w-5 shrink-0 place-items-center ${tab === id ? 'text-accent' : ''}`}>{icon}</span>
                        <span className="min-w-0 break-words">{label}</span>
                        {tab === id && <ChevronRight aria-hidden="true" className="ml-auto shrink-0 text-accent" sx={{ fontSize: 13 }} />}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </nav>

          {/* Tab content */}
          <div className={`flex-1 overflow-y-auto min-w-0 ${tab === 'models' ? 'px-5 py-4 max-sm:px-3' : 'p-6 max-sm:p-4'}`}>
            {isOfflineSettings(settings) && ['api', 'github', 'vercel', 'aws', 'railway'].includes(tab) && (
              <div className="mb-4 flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2 text-xs text-muted">
                <span>Offline mode: connections are not checked until you ask.</span>
                <button type="button" onClick={checkConnections} className="shrink-0 rounded border border-border px-2 py-1 text-ink hover:bg-overlay">
                  Check connection
                </button>
              </div>
            )}
            {tab === 'api' && (
              <div className="space-y-4">
                {/* Anthropic / Claude Key */}
                <div>
                  <SectionHeader title="Anthropic API Key" subtitle="Required — SurgicalAI runs on Claude" />
                  <div className="mt-3">
                    <div className="flex gap-2">
                      <div className="relative flex-1">
                        <input
                          type={showAnthropicKey ? 'text' : 'password'}
                          value={anthropicKey}
                          onChange={(e) => { setAnthropicKey(e.target.value); setAnthropicStatus('idle') }}
                          onPaste={(e) => {
                            e.preventDefault()
                            const pasted = e.clipboardData.getData('text').trim()
                            if (pasted) { setAnthropicKey(pasted); setAnthropicStatus('idle') }
                          }}
                          placeholder={settings?.anthropic_api_key_set ? '\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022' : 'sk-ant-api03-\u2026'}
                          className={`input pr-10 ${anthropicStatus === 'ok' ? 'border-success focus:border-success' : anthropicStatus === 'error' ? 'border-danger' : ''}`}
                          onKeyDown={(e) => e.key === 'Enter' && handleVerifyAnthropicKey()}
                          autoComplete="off"
                          spellCheck={false}
                        />
                        <button
                          onClick={() => setShowAnthropicKey(!showAnthropicKey)}
                          className="absolute right-3 top-1/2 -translate-y-1/2 text-faint hover:text-muted"
                        >
                          {showAnthropicKey ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
                        </button>
                      </div>
                      <button
                        onClick={handleVerifyAnthropicKey}
                        disabled={anthropicVerifying || !anthropicKey.trim()}
                        className="btn-primary px-5 disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        {anthropicVerifying ? '\u2026' : 'Verify'}
                      </button>
                    </div>
                    {settings?.anthropic_api_key_set && anthropicStatus === 'idle' && (
                      <div className="flex items-center gap-1.5 mt-2 text-success text-xs">
                        <CheckCircle sx={{ fontSize: 12 }} /> Claude API key configured
                      </div>
                    )}
                    {anthropicStatus === 'ok' && <div className="text-success text-xs mt-2">{anthropicMessage}</div>}
                    {anthropicStatus === 'error' && <div className="text-danger text-xs mt-2">{anthropicMessage}</div>}
                    <div className="text-[11px] text-faint mt-2">
                      Get your key at{' '}
                      <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noopener" className="text-accent hover:underline">
                        console.anthropic.com
                      </a>
                      {' '}\u2014 enables Claude Sonnet 4 & Opus 4 with visible thinking
                    </div>
                  </div>
                </div>

                {/* OpenAI Key */}
                <div className="mt-6 pt-5 border-t border-border">
                  <SectionHeader title="OpenAI API Key" subtitle="Optional — enables GPT models" />
                  <div className="mt-3">
                    <div className="flex gap-2">
                      <div className="relative flex-1">
                        <input
                          type={showKey ? 'text' : 'password'}
                          value={apiKey}
                          onChange={(e) => { setApiKey(e.target.value); setKeyStatus('idle') }}
                          onPaste={(e) => {
                            e.preventDefault()
                            const pasted = e.clipboardData.getData('text').trim()
                            if (pasted) { setApiKey(pasted); setKeyStatus('idle') }
                          }}
                          placeholder={settings?.openai_api_key_set ? '\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022' : 'sk-proj-\u2026'}
                          className={`input pr-10 ${keyStatus === 'ok' ? 'border-success focus:border-success' : keyStatus === 'error' ? 'border-danger' : ''}`}
                          onKeyDown={(e) => e.key === 'Enter' && handleVerifyKey()}
                          autoComplete="off"
                          spellCheck={false}
                        />
                        <button
                          onClick={() => setShowKey(!showKey)}
                          className="absolute right-3 top-1/2 -translate-y-1/2 text-faint hover:text-muted"
                        >
                          {showKey ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
                        </button>
                      </div>
                      <button
                        onClick={handleVerifyKey}
                        disabled={verifying || !apiKey.trim()}
                        className="btn-primary px-5 disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        {verifying ? '\u2026' : 'Verify'}
                      </button>
                    </div>
                    {settings?.openai_api_key_set && keyStatus === 'idle' && (
                      <div className="flex items-center gap-1.5 mt-2 text-success text-xs">
                        <CheckCircle sx={{ fontSize: 12 }} /> OpenAI API key configured
                      </div>
                    )}
                    {keyStatus === 'ok' && <div className="text-success text-xs mt-2">{keyMessage}</div>}
                    {keyStatus === 'error' && <div className="text-danger text-xs mt-2">{keyMessage}</div>}
                    <div className="text-[11px] text-faint mt-2">
                      Get your key at{' '}
                      <a href="https://platform.openai.com/api-keys" target="_blank" rel="noopener" className="text-accent hover:underline">
                        platform.openai.com
                      </a>
                      {' '}\u2014 enables GPT models
                    </div>
                  </div>
                </div>

                {/* xAI Grok Key */}
                <div className="mt-6 pt-5 border-t border-border">
                  <SectionHeader title="xAI Grok API Key" subtitle="Optional — enables Grok 4.5" />
                  <div className="mt-3">
                    <div className="flex gap-2">
                      <div className="relative flex-1">
                        <input
                          type={showGrokKey ? 'text' : 'password'}
                          value={grokKey}
                          onChange={(e) => { setGrokKey(e.target.value); setGrokStatus('idle') }}
                          onPaste={(e) => {
                            e.preventDefault()
                            const pasted = e.clipboardData.getData('text').trim()
                            if (pasted) { setGrokKey(pasted); setGrokStatus('idle'); clientLog('grok_key_pasted', { keyLength: pasted.length }) }
                          }}
                          placeholder={grokConnected ? '\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022' : 'xai-\u2026'}
                          className={`input pr-10 ${grokStatus === 'ok' ? 'border-success focus:border-success' : grokStatus === 'error' ? 'border-danger' : ''}`}
                          onKeyDown={(e) => e.key === 'Enter' && handleVerifyGrokKey()}
                          autoComplete="off"
                          spellCheck={false}
                        />
                        <button
                          onClick={() => { setShowGrokKey(!showGrokKey); clientLog('grok_key_visibility_toggled', { visible: !showGrokKey }) }}
                          className="absolute right-3 top-1/2 -translate-y-1/2 text-faint hover:text-muted"
                        >
                          {showGrokKey ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
                        </button>
                      </div>
                      <button
                        onClick={handleVerifyGrokKey}
                        disabled={grokVerifying || !grokKey.trim()}
                        className="btn-primary px-5 disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        {grokVerifying ? '\u2026' : 'Verify'}
                      </button>
                    </div>
                    {grokConnected && grokStatus === 'idle' && (
                      <div className="flex items-center gap-1.5 mt-2 text-success text-xs">
                        <CheckCircle sx={{ fontSize: 12 }} /> xAI Grok API key configured
                      </div>
                    )}
                    {grokStatus === 'ok' && <div className="text-success text-xs mt-2">{grokMessage}</div>}
                    {grokStatus === 'error' && <div className="text-danger text-xs mt-2">{grokMessage}</div>}
                    <div className="text-[11px] text-faint mt-2">
                      Get your key at{' '}
                      <a href="https://console.x.ai/team/default/api-keys" target="_blank" rel="noopener" className="text-accent hover:underline"
                         onClick={() => clientLog('grok_console_link_clicked', {})}>
                        console.x.ai
                      </a>
                      {' '}{'\u2014'} enables Grok 4.7 / 4.6 / 4.5 (500K context, reasoning)
                    </div>
                  </div>
                </div>

                {false && <div className="mt-6 pt-5 border-t border-border">
                  <SectionHeader title="Google Gemini API Key" subtitle="Enables Gemini 2.5 Pro/Flash" />
                </div>}
              </div>
            )}

            {tab === 'models' && (
              <div className="space-y-3 [container-type:inline-size]">
                <header className="pb-1">
                  <div className="flex items-center gap-1 text-xs font-medium text-muted">Workspace <ChevronRight sx={{ fontSize: 12 }} /> Models</div>
                  <h2 className="mt-1 text-2xl font-bold tracking-tight text-ink">Models</h2>
                  <p className="mt-1 text-sm text-muted">Choose the default model and manage how agents work.</p>
                </header>
                <section className={`${modelCard} border-accent/35 bg-gradient-to-br from-accent/10 to-overlay/60`} aria-label="Model configuration">
                  <ModelCardHeading icon={<Memory sx={{ fontSize: 18 }} />} title="Model Configuration" subtitle="Select which AI model powers SurgicalAI" accent />

                  <div className="mt-3">
                    <div className="mb-1.5 text-xs font-semibold text-ink" id="settings-model-label">AI Model</div>
                    <SettingsModelSelect value={form.architect_model} onChange={upd('architect_model')} options={(() => {
                      const catalog: ModelOption[] = models.filter(m => m.role === 'architect')
                        .map(m => ({ value: m.id, label: m.name, description: m.description, cost: '$'.repeat(m.cost || 1) }))
                      const note = missingModelNote(form.architect_model, models.map(m => m.id), !!settings?.openai_api_key_set)
                      if (note) catalog.unshift({ value: form.architect_model, label: form.architect_model, description: note, disabled: true })
                      return catalog
                    })()} />
                  </div>
                  <div className="mt-3 grid grid-cols-1 gap-3 [@container(min-width:420px)]:grid-cols-2">
                    {(() => {
                      const selected = models.find((m) => m.id === form.architect_model)
                      const options = effortOptions(selected)
                      if (options.length === 0) return null
                      if (form.reasoning_effort && !options.some((o) => o.value === form.reasoning_effort)) {
                        options.push({ value: form.reasoning_effort, label: form.reasoning_effort })
                      }
                      return (
                        <div className="min-w-0">
                          <label htmlFor="settings-model-effort" className="mb-1.5 flex min-h-5 items-center text-xs font-semibold text-ink">Effort</label>
                          <Select id="settings-model-effort" value={form.reasoning_effort} onChange={upd('reasoning_effort')} options={options} />
                          <p className="mt-1.5 text-xs leading-relaxed text-muted">Applies to every call. A level this model does not support is rounded to the nearest one it does. Higher effort is slower and costs more.</p>
                        </div>
                      )
                    })()}
                    {(() => {
                      const id = form.architect_model
                      const bounds = form.ollama_enabled ? undefined : models.find((m) => m.id === id)?.context_budget
                      const saved = settings?.context_budgets?.[id]
                      const value = budgetDrafts[id] ?? (saved === undefined ? '' : String(saved))
                      const setValue = (text: string) => {
                        setBudgetError('')
                        setBudgetDrafts((drafts) => ({ ...drafts, [id]: text }))
                      }
                      const invalid = !!bounds && value !== '' && (!/^\d+$/.test(value) || Number(value) < bounds.app_minimum || Number(value) > bounds.model_maximum)
                      return (
                        <div className="min-w-0">
                          <label htmlFor="settings-context-budget" className="mb-1.5 flex min-h-5 items-center text-xs font-semibold text-ink">Context budget</label>
                          <input id="settings-context-budget" className="input min-w-0 w-full tabular-nums" type="text" inputMode="numeric"
                            disabled={!bounds} aria-invalid={invalid} aria-describedby="settings-context-help"
                            placeholder={bounds ? `Model maximum (${bounds.model_maximum.toLocaleString()})` : 'Managed by model'}
                            value={bounds ? value : ''} onChange={(e) => setValue(e.target.value)} />
                          <div id="settings-context-help" className="mt-1.5 space-y-1 text-xs leading-relaxed text-muted">
                            {bounds ? <>
                              <p className={invalid ? 'text-danger' : undefined}>App minimum: {bounds.app_minimum.toLocaleString()} · Model maximum: {bounds.model_maximum.toLocaleString()} tokens.</p>
                              <p>A lower budget helps SurgicalAI trim older tool output sooner. It does not resize the model’s window. Leave blank to use the maximum.</p>
                              {value !== '' && <button type="button" className="font-semibold text-accent hover:underline" onClick={() => setValue('')}>Use model maximum</button>}
                            </> : <p>{form.ollama_enabled ? 'Offline models manage context separately.' : 'No configurable budget is available for this model.'}</p>}
                            {budgetError && <p className="text-danger" role="alert">{budgetError}</p>}
                          </div>
                        </div>
                      )
                    })()}
                  </div>

                  {!form.architect_model.startsWith('claude-') && !form.architect_model.startsWith('gpt-5') && !form.architect_model.startsWith('gpt-6') && (
                  <div className="mt-3 border-t border-border pt-3">
                    <Field label={`Temperature: ${form.temperature_architect}`}>
                      <input type="range" min="0" max="1" step="0.1" value={form.temperature_architect}
                        onChange={(e) => upd('temperature_architect')(parseFloat(e.target.value))} className="w-full accent-accent" />
                      <div className="flex justify-between text-[10px] text-faint mt-0.5">
                        <span>0 \u2014 precise</span><span>1 \u2014 creative</span>
                      </div>
                    </Field>
                  </div>
                  )}
                </section>
                {/* Confidence Threshold slider hidden — not wired to pipeline (uses hardcoded 8/10 gate) */}

                <section className={modelCard}>
                  <ModelCardHeading icon={<Code sx={{ fontSize: 16 }} />} title="Git" subtitle="Let the agent branch, commit, push, and open pull requests on the open folder" />
                  <label className={`${modelRow} cursor-pointer`}>
                    <input
                      type="checkbox"
                      checked={form.git_agent_tools}
                      onChange={(e) => upd('git_agent_tools')(e.target.checked)}
                      className={modelSwitch}
                    />
                    <div>
                      <div className="text-sm font-medium text-ink">Let the agent run git</div>
                      <div className="text-xs text-muted mt-0.5">
                        Reads and local commits on a branch run immediately. Push, opening a pull request,
                        and merging ask you first. Commands that delete work are refused.
                      </div>
                    </div>
                  </label>
                </section>

                <section className={modelCard}>
                  <ModelCardHeading icon={<FactCheck sx={{ fontSize: 17 }} />} title="Review" subtitle="Checks that run after an edit is shown" />
                  <label className={`${modelRow} cursor-pointer`}>
                    <input
                      type="checkbox"
                      checked={form.qa_enabled}
                      onChange={(e) => upd('qa_enabled')(e.target.checked)}
                      className={modelSwitch}
                    />
                    <div>
                      <div className="text-sm font-medium text-ink">Check edits after they appear</div>
                      <div className="text-xs text-muted mt-0.5">Turn this off to skip the review pass.</div>
                    </div>
                  </label>
                  <label className={`${modelRow} cursor-pointer`}>
                    <input
                      type="checkbox"
                      checked={form.qa_diff_first}
                      onChange={(e) => upd('qa_diff_first')(e.target.checked)}
                      className={modelSwitch}
                    />
                    <div>
                      <div className="text-sm font-medium text-ink">Show the diff before the review finishes</div>
                      <div className="text-xs text-muted mt-0.5">The review result arrives on the card after the diff.</div>
                    </div>
                  </label>
                  <div className="mt-2 flex items-center justify-between gap-3 border-t border-border/70 pt-2.5">
                    <span className="relative flex items-center gap-1">
                      <label htmlFor="settings-fix-rounds" className="text-sm font-medium text-ink">Automatic fix rounds</label>
                      <HealModelsHelp />
                    </span>
                    <input
                      type="number"
                      id="settings-fix-rounds"
                      min={0}
                      max={3}
                      value={form.qa_auto_fix_rounds}
                      onChange={(e) => upd('qa_auto_fix_rounds')(Math.max(0, Number(e.target.value) || 0))}
                      className="input !w-20"
                    />
                  </div>
                </section>

                <section className={modelCard}>
                  <ModelCardHeading icon={<Computer sx={{ fontSize: 17 }} />} title="This Mac" subtitle="Let agents run commands and read or write files on this computer" />
                  <label className={`${modelRow} cursor-pointer`}>
                    <input
                      type="checkbox"
                      checked={form.local_agent_tools}
                      onChange={(e) => upd('local_agent_tools')(e.target.checked)}
                      className={modelSwitch}
                    />
                    <div>
                      <div className="text-sm font-medium text-ink">Let agents use my computer</div>
                      <div className="text-xs text-muted mt-0.5">
                        On by default. Reads run immediately. Changes, installs, deletes,
                        and anything outside the open folder ask you first.
                        {localHelper === false ? ' The Mac helper is not running.' : ''}
                        {localHelper === true ? ' The Mac helper is running.' : ''}
                      </div>
                    </div>
                  </label>
                  {localRules.length > 0 && (
                    <ul className="mt-3 space-y-1">
                      {localRules.map((rule) => (
                        <li key={rule} className="flex items-center justify-between gap-2 text-xs">
                          <span className="min-w-0 break-all font-mono text-ink">{rule}</span>
                          <button
                            type="button"
                            className="text-muted hover:text-ink"
                            onClick={() => {
                              const next = localRules.filter((item) => item !== rule)
                              setLocalRules(next)
                              api.settings.saveLocalAllowlist(next).catch(() => {})
                            }}
                          >
                            Remove
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
                <div className={`${modelCard} items-start gap-2.5 [&:not(:has(>section))]:hidden flex [&>section]:!mt-0 [&>section]:!border-0 [&>section]:!pt-0`}>
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-border bg-surface text-muted"><Terminal sx={{ fontSize: 17 }} /></span>
                  <ProcessSettingsSection />
                </div>

                <section className={modelCard}>
                  <ModelCardHeading icon={<Language sx={{ fontSize: 17 }} />} title="Web Search" subtitle="Claude looks things up live before answering — real-time facts, cited sources" />
                  <label className={`${modelRow} cursor-pointer`}>
                    <input
                      type="checkbox"
                      checked={form.web_search_enabled}
                      onChange={(e) => {
                        const next = e.target.checked
                        upd('web_search_enabled')(next)
                        clientLog('settings_web_search_enabled_toggled', { enabled: next })
                      }}
                      className={modelSwitch}
                    />
                    <div>
                      <div className="text-sm font-medium text-ink">Enable web search in Ask &amp; Plan mode</div>
                      <div className="text-xs text-muted mt-0.5">
                        Claude-only. When on, Claude can search the web and cite sources while answering
                        questions or planning — before any code changes are made. Editing (Edit/Agent mode)
                        has its own separate "Research" checkbox in the message box, since edits are riskier
                        to base on unreviewed live results by default.
                      </div>
                    </div>
                  </label>
                </section>

                <section className={modelCard}>
                  <OfflineModeHelp />
                  <label className={`${modelRow} cursor-pointer`}>
                    <input type="checkbox" checked={form.ollama_enabled} onChange={(e) => upd('ollama_enabled')(e.target.checked)}
                      className={modelSwitch} />
                    <div>
                      <div className="text-sm font-medium text-ink">Enable offline mode (local models via Ollama)</div>
                      <div className="text-xs text-muted mt-0.5">
                        Local chat and edits. Small models are plain chat; the large models can also read files and propose changes. Use the info icon for details.
                      </div>
                    </div>
                  </label>

                  {form.ollama_enabled && (
                    <div className="space-y-3 mt-4">
                      <Field label="Ollama server URL">
                        <input type="text" value={form.ollama_base_url} onChange={(e) => upd('ollama_base_url')(e.target.value)}
                          placeholder="http://localhost:11434"
                          className="w-full bg-overlay border border-border rounded-lg px-3 py-2 text-sm text-ink" />
                      </Field>
                      <Field label="Model">
                        <input type="text" value={form.ollama_model} onChange={(e) => upd('ollama_model')(e.target.value)}
                          placeholder="qwen2.5-coder:7b"
                          className="w-full bg-overlay border border-border rounded-lg px-3 py-2 text-sm text-ink" />
                      </Field>
                      <Field label="Thinking (large local models)">
                        <Select id="settings-offline-thinking" value={form.offline_thinking} onChange={upd('offline_thinking')}
                          options={[
                            { value: '', label: 'Default (on)' },
                            { value: 'off', label: 'Off' },
                            { value: 'low', label: 'Low' },
                            { value: 'medium', label: 'Medium' },
                            { value: 'high', label: 'High' },
                            { value: 'xhigh', label: 'Maximum' },
                          ]} />
                        <p className="mt-1.5 text-xs text-muted">Thinking makes replies slower. Muse cannot turn it off. A level a model lacks is rounded to the nearest one.</p>
                      </Field>
                      {ctxModel && (
                        <Field label="Context window">
                          <Select
                            id="settings-offline-ctx"
                            value={String(shownContext(form.offline_context_window, ctxModel))}
                            onChange={(next) => {
                              const tokens = Number(next)
                              upd('offline_context_window')(tokens === ctxModel.ctx_min ? 0 : tokens)
                              setCtxConfirmed(false)
                              setCtxError('')
                            }}
                            options={contextOptions(ctxModel, shownContext(form.offline_context_window, ctxModel))}
                          />
                          <p className="mt-1.5 text-xs text-muted">
                            {ctxModel.label} supports up to {(ctxModel.max_ctx ?? 0).toLocaleString()} tokens.
                            This Mac is comfortable up to {(ctxModel.ctx_safe_max ?? 0).toLocaleString()}.
                            A larger window uses more memory and is slower.
                          </p>
                          {ctxNeedsConfirm && (
                            <label className="mt-2 flex items-start gap-2 text-xs text-ink">
                              <input
                                type="checkbox"
                                className="mt-0.5"
                                checked={ctxConfirmed}
                                onChange={(e) => {
                                  setCtxConfirmed(e.target.checked)
                                  setCtxError('')
                                }}
                              />
                              <span>
                                Use {shownContext(form.offline_context_window, ctxModel).toLocaleString()} tokens anyway. This is above the comfort cap for this Mac
                                {ollamaCatalog?.system_ram_gb != null ? ` (${ollamaCatalog.system_ram_gb} GB)` : ''}.
                              </span>
                            </label>
                          )}
                          {ctxError && <p className="mt-1.5 text-xs text-danger" role="alert">{ctxError}</p>}
                        </Field>
                      )}
                      {!settings?.is_hosted && (
                        <div className="space-y-3">
                          <div className="text-xs font-medium text-ink">Local models</div>
                          {ollamaCatalog && !ollamaCatalog.reachable && (
                            <div className="text-xs text-muted">
                              {ollamaCatalog.detail || 'Ollama is not answering. Open the Ollama app on this Mac. Stay on the SurgicalAI page.'}
                            </div>
                          )}
                          {ollamaSettingsDirty && (
                            <div className="text-xs text-muted">Save settings first to download models.</div>
                          )}
                          <div className="text-xs text-faint">
                            Closing Settings pauses the download. Download again to resume.
                          </div>
                          {pullError && <div className="text-xs text-red-500">{pullError}</div>}
                          {(ollamaCatalog?.models ?? [])
                            .filter((m) => !m.large)
                            .map((m) => (
                              <OllamaCatalogCard
                                key={m.id}
                                m={m}
                                pulling={pulls[m.id]}
                                ollamaSettingsDirty={ollamaSettingsDirty}
                                systemRamGb={ollamaCatalog?.system_ram_gb ?? null}
                                onDownload={() => startOllamaPull(m.id)}
                              />
                            ))}
                          {(ollamaCatalog?.models ?? []).some((m) => m.large) && (
                            <div className="space-y-2 pt-2 border-t border-border">
                              <div className="text-xs font-medium text-ink">Large models</div>
                              <p className="text-xs text-muted">
                                Each needs a Mac with 32 GB of memory or more. About 18 to 37 GB to download. They
                                appear in the chat model picker only after they are downloaded.
                              </p>
                              {(ollamaCatalog?.models ?? [])
                                .filter((m) => m.large)
                                .map((m) => (
                                  <OllamaCatalogCard
                                    key={m.id}
                                    m={m}
                                    pulling={pulls[m.id]}
                                    ollamaSettingsDirty={ollamaSettingsDirty}
                                    systemRamGb={ollamaCatalog?.system_ram_gb ?? null}
                                    onDownload={() => startOllamaPull(m.id)}
                                  />
                                ))}
                            </div>
                          )}
                        </div>
                      )}
                      <div className="text-xs text-faint">
                        Requires Ollama running locally with the model pulled (<code className="font-mono bg-overlay px-1 rounded">ollama pull qwen2.5-coder:7b</code>).
                      </div>
                    </div>
                  )}
                </section>

                {!settings?.is_hosted && (
                  <div className={modelCard}>
                    <SemanticSearchSection
                      baseUrl={form.ollama_base_url}
                      ollamaSettingsDirty={ollamaSettingsDirty}
                    />
                  </div>
                )}
              </div>
            )}

            {tab === 'workspace' && (
              <div className="space-y-4">
                {settings?.is_hosted ? (
                  <>
                    <SectionHeader title="Workspace" subtitle="Hosted instances don't expose a local filesystem" />
                    <div className="text-sm text-muted">
                      This is a hosted SurgicalAI instance, so there's no local folder for it to browse — connect a GitHub repository instead and SurgicalAI will read and edit files there.
                    </div>
                    <button
                      type="button"
                      onClick={() => setTab('github')}
                      className="btn-primary px-4 py-2 text-sm flex items-center gap-2 w-fit"
                    >
                      <GitHub sx={{ fontSize: 16 }} />
                      Connect GitHub
                    </button>
                  </>
                ) : (
                  <>
                    <SectionHeader title="Repositories" subtitle="Folders on this computer, and the chats inside them" />
                    <RepositoryManager />
                    <Field label="File browser fallback">
                      <div className="flex gap-2">
                        <input
                          value={form.workspace_path}
                          onChange={(e) => upd('workspace_path')(e.target.value)}
                          placeholder="/home/user/projects/my-app"
                          className="input flex-1"
                        />
                        <button
                          type="button"
                          onClick={handleBrowseDirectory}
                          disabled={browsingDir}
                          className="btn-ghost border border-border px-3 text-sm disabled:opacity-50 flex-shrink-0 flex items-center gap-1.5"
                        >
                          <FolderOpen sx={{ fontSize: 14 }} />
                          {browsingDir ? 'Opening…' : 'Browse…'}
                        </button>
                      </div>
                      <div className="text-[11px] text-faint mt-1">Opens automatically when the app starts</div>
                      <div className="text-[11px] text-faint mt-1">
                        Browse opens a Finder folder dialog. In Docker it uses the macOS folder helper installed by ./docker-rebuild-local.sh. If that isn't running, type the path.
                      </div>
                    </Field>
                  </>
                )}
              </div>
            )}

            {tab === 'editor' && (
              <div className="space-y-5">
                <div className="space-y-2">
                  <label className="text-xs font-semibold text-ink">Theme</label>
                  <div className="flex gap-2">
                    <button
                      onClick={() => setTheme('dark')}
                      className={`flex items-center gap-2 px-3 py-2 rounded-lg border text-xs font-medium transition ${
                        theme === 'dark'
                          ? 'border-accent bg-accent/10 text-accent'
                          : 'border-border bg-surface text-muted hover:text-ink'
                      }`}
                    >
                      <DarkMode sx={{ fontSize: 14 }} /> Dark
                    </button>
                    <button
                      onClick={() => setTheme('light')}
                      className={`flex items-center gap-2 px-3 py-2 rounded-lg border text-xs font-medium transition ${
                        theme === 'light'
                          ? 'border-accent bg-accent/10 text-accent'
                          : 'border-border bg-surface text-muted hover:text-ink'
                      }`}
                    >
                      <LightMode sx={{ fontSize: 14 }} /> Light
                    </button>
                  </div>
                </div>

                <SectionHeader title="Editor" subtitle="Monaco editor preferences" />
                <Field label={`Font size: ${form.font_size}px`}>
                  <input type="range" min="11" max="20" step="1" value={form.font_size}
                    onChange={(e) => upd('font_size')(parseInt(e.target.value))} className="w-full accent-accent" />
                  <div className="flex justify-between text-[10px] text-faint mt-0.5"><span>11px</span><span>20px</span></div>
                </Field>
                <label className="flex items-start gap-3 cursor-pointer group">
                  <input type="checkbox" checked={form.auto_backup} onChange={(e) => upd('auto_backup')(e.target.checked)}
                    className="mt-0.5 accent-accent" />
                  <div>
                    <div className="text-sm font-medium text-ink">Auto-backup before every surgical change (local files)</div>
                    <div className="text-xs text-muted mt-0.5">When editing files directly on disk from the Surgical panel, saves a timestamped copy to <code className="font-mono text-[10px] bg-overlay px-1 rounded">.surgicalai_backups/</code> before every change</div>
                  </div>
                </label>
                <div className="flex items-start gap-3">
                  <div className="mt-0.5 w-4 h-4 flex-shrink-0" />
                  <div>
                    <div className="text-sm font-medium text-ink">Version history — always on, everywhere</div>
                    <div className="text-xs text-muted mt-0.5">Every applied change to a session file is saved as a restorable checkpoint — not just the last one. Click <span className="font-medium text-ink">History</span> next to any file's changes to browse and restore any previous version.</div>
                  </div>
                </div>
              </div>
            )}

            {tab === 'users' && (
              <div className="space-y-5">
                <AdminUsersPanel />
              </div>
            )}

            {tab === 'github' && (
              <div className="space-y-5">
                <SectionHeader
                  title="GitHub Integration"
                  subtitle="Connect your GitHub account to browse repos, load files, and push commits directly from SurgicalAI"
                />

                <GitHubAppPanel />

                <WriteAccessStatus refreshKey={githubReadinessKey} />

                <div className="text-xs text-muted uppercase tracking-wide pt-2">
                  {githubAppEnabled ? 'Legacy: Personal Access Token' : 'Personal Access Token'}
                </div>

                {githubStatus?.connected ? (
                  <div className="space-y-4">
                    <div className="flex items-center gap-3 p-3 rounded-lg border border-green-500/30 bg-green-500/10 flex-wrap">
                      {githubStatus.avatar_url && (
                        <img src={githubStatus.avatar_url} alt="avatar" className="w-9 h-9 rounded-full border border-border flex-shrink-0" />
                      )}
                      <div className="flex-1 min-w-0">
                        <div className="text-sm font-semibold text-green-400">Connected as @{githubStatus.username}</div>
                        <div className="text-xs text-muted">Your repositories are available in the GitHub sidebar tab</div>
                      </div>
                      <button
                        onClick={handleDisconnectGithub}
                        className="text-xs text-red-400 hover:text-red-300 border border-red-500/30 rounded px-3 py-1.5 hover:bg-red-500/10 transition-colors flex-shrink-0"
                      >
                        Disconnect
                      </button>
                    </div>
                    {githubStatusMsg && <div className="text-xs text-muted">{githubStatusMsg}</div>}
                  </div>
                ) : (
                  <div className="space-y-4">
                    <Field label="Personal Access Token">
                      <div className="flex gap-2 max-sm:flex-col">
                        <input
                          type="password"
                          className="input flex-1"
                          placeholder="ghp_xxxxxxxxxxxxxxxxxxxx"
                          value={githubPat}
                          onChange={(e) => setGithubPat(e.target.value)}
                          onKeyDown={(e) => e.key === 'Enter' && handleConnectGithub()}
                        />
                        <button
                          onClick={handleConnectGithub}
                          disabled={githubConnecting || !githubPat.trim()}
                          className="btn-primary px-4 text-sm disabled:opacity-50 max-sm:w-full"
                        >
                          {githubConnecting ? 'Connecting\u2026' : 'Connect'}
                        </button>
                      </div>
                    </Field>

                    {githubStatusMsg && (
                      <div className={`text-xs px-3 py-2 rounded ${githubStatusMsg.includes('success') ? 'text-green-400 bg-green-500/10' : 'text-red-400 bg-red-500/10'}`}>
                        {githubStatusMsg}
                      </div>
                    )}

                    <div className="text-xs text-muted space-y-1 p-3 rounded-lg bg-surface border border-border">
                      <div className="font-medium text-ink mb-2">How to get a token:</div>
                      <div>1. Go to <a href="https://github.com/settings/tokens" target="_blank" rel="noreferrer" className="text-blue-400 hover:underline">github.com/settings/tokens</a></div>
                      <div>2. Click <strong className="text-ink">"Generate new token (classic)"</strong></div>
                      <div>3. Select the <strong className="text-ink">repo</strong> and <strong className="text-ink">read:user</strong> scopes</div>
                      <div>4. Copy the token and paste it above</div>
                      <p className="pt-2 text-muted">
                        The Mac app uses this token for git push, pull requests, and merge.
                        Classic scopes: <strong className="text-ink">repo</strong>, <strong className="text-ink">workflow</strong>.
                        Fine-grained tokens need Contents and Pull requests: Read and write on the repository.
                      </p>
                    </div>
                  </div>
                )}
              </div>
            )}

            {tab === 'vercel' && (
              <div className="space-y-5">
                <SectionHeader
                  title="Vercel Integration"
                  subtitle="Connect your Vercel account to monitor deployments and read build logs from SurgicalAI"
                />

                {vercelStatus?.connected ? (
                  <div className="flex flex-col gap-3">
                    <div className="flex items-center gap-3 p-3 rounded-lg border border-green-500/30 bg-green-500/10 flex-wrap">
                      {vercelStatus.avatar_url && (
                        <img src={vercelStatus.avatar_url} alt="avatar" className="w-9 h-9 rounded-full border border-border flex-shrink-0" />
                      )}
                      <div className="flex-1 min-w-0">
                        <div className="text-sm font-semibold text-green-400">Connected as {vercelStatus.username || vercelStatus.email}</div>
                        <div className="text-xs text-muted">Your projects are available in the Vercel sidebar tab</div>
                      </div>
                      <button
                        onClick={handleDisconnectVercel}
                        className="text-xs text-red-400 hover:text-red-300 border border-red-500/30 rounded px-3 py-1.5 hover:bg-red-500/10 transition-colors flex-shrink-0"
                      >
                        Disconnect
                      </button>
                    </div>
                    {vercelStatusMsg && <div className="text-xs text-muted">{vercelStatusMsg}</div>}
                  </div>
                ) : (
                  <div className="space-y-4">
                    <Field label="Personal Access Token">
                      <div className="flex gap-2">
                        <input
                          type="password"
                          className="input flex-1 font-mono"
                          placeholder="vercel_pat_\u2026"
                          value={vercelToken}
                          onChange={e => setVercelToken(e.target.value)}
                          onKeyDown={(e) => e.key === 'Enter' && handleConnectVercel()}
                        />
                        <button
                          onClick={handleConnectVercel}
                          disabled={vercelConnecting || !vercelToken.trim()}
                          className="btn-primary px-4 text-sm disabled:opacity-50"
                        >
                          {vercelConnecting ? 'Connecting\u2026' : 'Connect'}
                        </button>
                      </div>
                    </Field>
                    {vercelStatusMsg && (
                      <div className={`text-xs px-3 py-2 rounded ${vercelStatusMsg.includes('success') ? 'text-green-400 bg-green-500/10' : 'text-red-400 bg-red-500/10'}`}>
                        {vercelStatusMsg}
                      </div>
                    )}
                    <div className="text-xs text-muted space-y-1 p-3 rounded-lg bg-surface border border-border">
                      <div className="font-medium text-ink mb-2">How to get a token:</div>
                      <div>1. Go to <a href="https://vercel.com/account/tokens" target="_blank" rel="noreferrer" className="text-blue-400 hover:underline">vercel.com/account/tokens</a></div>
                      <div>2. Click <strong className="text-ink">Create Token</strong></div>
                      <div>3. Give it a name and set scope to your team</div>
                      <div>4. Copy the token and paste it above — creating a new token does NOT deactivate existing ones</div>
                    </div>
                  </div>
                )}
              </div>
            )}

            {tab === 'aws' && (
              <div className="space-y-4">
                <div>
                  <div className="text-sm font-semibold text-ink">AWS CLI</div>
                  <p className="text-[12px] text-muted mt-1">Connect an access key. Agents and the sidebar terminal use this account.</p>
                </div>
                {awsStatus?.connected ? (
                  <div className="text-[12px] text-ink space-y-1">
                    <div>Account {awsStatus.account}</div>
                    <div className="text-muted break-all">{awsStatus.arn}</div>
                    <div className="text-muted">{awsStatus.region} · {awsStatus.access_key_id}</div>
                    {awsStatus.cli_version && (
                      <div className="text-muted truncate" title={awsStatus.cli_version}>{shortAwsCli(awsStatus.cli_version)}</div>
                    )}
                    <button
                      type="button"
                      className="btn-ghost mt-2"
                      onClick={() => setAwsConnectOpen(true)}
                    >
                      Manage account
                    </button>
                  </div>
                ) : (
                  <button type="button" className="btn-primary" onClick={() => setAwsConnectOpen(true)}>Connect AWS</button>
                )}
                <AwsConnectModal
                  open={awsConnectOpen}
                  onClose={() => setAwsConnectOpen(false)}
                  onConnected={() => { api.aws.status().then(setAwsStatus).catch(() => {}) }}
                />
              </div>
            )}
            {tab === 'railway' && (
              <div className="space-y-5">
                <SectionHeader
                  title="Railway Integration"
                  subtitle="Connect your Railway account to monitor services and deployments from SurgicalAI"
                />

                {railwayStatus?.connected ? (
                  <div className="flex flex-col gap-3">
                    <div className="flex items-center gap-3 p-3 rounded-lg border border-green-500/30 bg-green-500/10 flex-wrap">
                      <div className="w-9 h-9 rounded-full bg-red-600/20 border border-red-500/30 flex items-center justify-center flex-shrink-0 text-red-400 font-bold text-sm">R</div>
                      <div className="flex-1 min-w-0">
                        <div className="text-sm font-semibold text-green-400">Connected as {railwayStatus.name || railwayStatus.email}</div>
                        <div className="text-xs text-muted">Your projects are available in the Railway sidebar tab</div>
                      </div>
                      <button
                        onClick={handleDisconnectRailway}
                        className="text-xs text-red-400 hover:text-red-300 border border-red-500/30 rounded px-3 py-1.5 hover:bg-red-500/10 transition-colors flex-shrink-0"
                      >
                        Disconnect
                      </button>
                    </div>
                    {railwayStatusMsg && <div className="text-xs text-muted">{railwayStatusMsg}</div>}
                  </div>
                ) : (
                  <div className="space-y-4">
                    <Field label="Personal Access Token">
                      <div className="flex gap-2">
                        <input
                          type="password"
                          className="input flex-1 font-mono"
                          placeholder="railway_token_…"
                          value={railwayToken}
                          onChange={e => setRailwayToken(e.target.value)}
                          onKeyDown={(e) => e.key === 'Enter' && handleConnectRailway()}
                        />
                        <button
                          onClick={handleConnectRailway}
                          disabled={railwayConnecting || !railwayToken.trim()}
                          className="btn-primary px-4 text-sm disabled:opacity-50"
                        >
                          {railwayConnecting ? 'Connecting…' : 'Connect'}
                        </button>
                      </div>
                    </Field>
                    {railwayStatusMsg && (
                      <div className={`text-xs px-3 py-2 rounded ${railwayStatusMsg.includes('success') ? 'text-green-400 bg-green-500/10' : 'text-red-400 bg-red-500/10'}`}>
                        {railwayStatusMsg}
                      </div>
                    )}
                    <div className="text-xs text-muted space-y-1 p-3 rounded-lg bg-surface border border-border">
                      <div className="font-medium text-ink mb-2">How to get a token:</div>
                      <div>1. Go to <a href="https://railway.com/account/tokens" target="_blank" rel="noreferrer" className="text-blue-400 hover:underline">railway.com/account/tokens</a></div>
                      <div>2. Click <strong className="text-ink">New Token</strong></div>
                      <div>3. Give it a name (e.g. "SurgicalAI")</div>
                      <div>4. Copy the token and paste it above</div>
                    </div>
                  </div>
                )}
              </div>
            )}

            {tab === 'mcp' && (
              <McpPanel />
            )}

            {tab === 'debug' && (
              <DebugLogsPanel />
            )}

            {tab === 'security' && (
              <SecurityPanel
                pwCurrent={pwCurrent} setPwCurrent={setPwCurrent}
                pwNew={pwNew} setPwNew={setPwNew}
                pwConfirm={pwConfirm} setPwConfirm={setPwConfirm}
                showPwCurrent={showPwCurrent} setShowPwCurrent={setShowPwCurrent}
                showPwNew={showPwNew} setShowPwNew={setShowPwNew}
                showPwConfirm={showPwConfirm} setShowPwConfirm={setShowPwConfirm}
                pwResult={pwResult} setPwResult={setPwResult}
                pwSaving={pwSaving}
                onChangePassword={handleChangePassword}
                pwStrength={pwStrength}
                pwStrengthLabel={pwStrengthLabel}
                pwStrengthColor={pwStrengthColor}
                pwStrengthText={pwStrengthText}
              />
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-3 px-6 py-4 border-t border-border flex-shrink-0">
          <button onClick={() => setSettingsOpen(false)} className="btn-ghost border border-border px-5 py-2 text-sm">Cancel</button>
          {tab !== 'users' && tab !== 'security' && tab !== 'debug' && tab !== 'mcp' && (
            <button
              onClick={handleSave}
              disabled={ctxNeedsConfirm && !ctxConfirmed}
              className="btn-primary px-6 disabled:opacity-50"
            >
              Save Settings
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

interface SecurityPanelProps {
  pwCurrent: string; setPwCurrent: (v: string) => void
  pwNew: string; setPwNew: (v: string) => void
  pwConfirm: string; setPwConfirm: (v: string) => void
  showPwCurrent: boolean; setShowPwCurrent: (fn: (v: boolean) => boolean) => void
  showPwNew: boolean; setShowPwNew: (fn: (v: boolean) => boolean) => void
  showPwConfirm: boolean; setShowPwConfirm: (fn: (v: boolean) => boolean) => void
  pwResult: { ok: boolean; msg: string } | null; setPwResult: (v: { ok: boolean; msg: string } | null) => void
  pwSaving: boolean
  onChangePassword: () => void
  pwStrength: (pw: string) => number
  pwStrengthLabel: string[]
  pwStrengthColor: string[]
  pwStrengthText: string[]
}

function SecurityPanel(props: SecurityPanelProps) {
  const {
    pwCurrent, setPwCurrent, pwNew, setPwNew, pwConfirm, setPwConfirm,
    showPwCurrent, setShowPwCurrent, showPwNew, setShowPwNew,
    showPwConfirm, setShowPwConfirm, pwResult, setPwResult,
    pwSaving, onChangePassword, pwStrength, pwStrengthLabel, pwStrengthColor, pwStrengthText,
  } = props

  const pwHas8     = pwNew.length >= 8
  const pwHasUpper = /[A-Z]/.test(pwNew)
  const pwHasLower = /[a-z]/.test(pwNew)
  const pwHasDigit = /[0-9]/.test(pwNew)

  const s = pwNew ? pwStrength(pwNew) : 0
  const pwResultCls = pwResult
    ? (pwResult.ok ? 'bg-green-500/10 border border-green-500/30 text-green-400' : 'bg-red-500/10 border border-red-500/30 text-red-400')
    : ''

  return (
    <div className="space-y-6 max-w-sm">
      <SectionHeader title="Change Password" subtitle="Enter your current password to set a new one" />

      <div>
        <div className="text-xs text-muted mb-1.5 font-medium">Current Password</div>
        <div className="relative">
          <input
            type={showPwCurrent ? 'text' : 'password'}
            className="input pr-10 w-full"
            placeholder="Your current password"
            value={pwCurrent}
            onChange={(e) => { setPwCurrent(e.target.value); setPwResult(null) }}
            autoComplete="current-password"
          />
          <button type="button" onClick={() => setShowPwCurrent(v => !v)} className="absolute right-3 top-1/2 -translate-y-1/2 text-muted hover:text-ink">
            {showPwCurrent ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
          </button>
        </div>
      </div>

      <div>
        <div className="text-xs text-muted mb-1.5 font-medium">New Password</div>
        <div className="relative">
          <input
            type={showPwNew ? 'text' : 'password'}
            className="input pr-10 w-full"
            placeholder="At least 8 chars, upper, lower, digit"
            value={pwNew}
            onChange={(e) => { setPwNew(e.target.value); setPwResult(null) }}
            autoComplete="new-password"
          />
          <button type="button" onClick={() => setShowPwNew(v => !v)} className="absolute right-3 top-1/2 -translate-y-1/2 text-muted hover:text-ink">
            {showPwNew ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
          </button>
        </div>
        {pwNew && (
          <div className="mt-2 space-y-1">
            <div className="flex gap-1">
              {[1,2,3,4].map(i => (
                <div key={i} className={`h-1 flex-1 rounded-full transition-colors ${i <= s ? pwStrengthColor[s] : 'bg-border'}`} />
              ))}
            </div>
            <div className={`text-[11px] font-medium ${pwStrengthText[s]}`}>
              {pwStrengthLabel[s]}
              {s < 3 && <span className="text-faint ml-1">&mdash; add uppercase, numbers, or symbols</span>}
            </div>
          </div>
        )}
      </div>

      <div>
        <div className="text-xs text-muted mb-1.5 font-medium">Confirm New Password</div>
        <div className="relative">
          <input
            type={showPwConfirm ? 'text' : 'password'}
            className="input pr-10 w-full"
            placeholder="Repeat your new password"
            value={pwConfirm}
            onChange={(e) => { setPwConfirm(e.target.value); setPwResult(null) }}
            autoComplete="new-password"
            onKeyDown={(e) => e.key === 'Enter' && onChangePassword()}
          />
          <button type="button" onClick={() => setShowPwConfirm(v => !v)} className="absolute right-3 top-1/2 -translate-y-1/2 text-muted hover:text-ink">
            {showPwConfirm ? <VisibilityOff sx={{ fontSize: 14 }} /> : <Visibility sx={{ fontSize: 14 }} />}
          </button>
        </div>
        {pwConfirm && pwNew && (
          <div className={`text-[11px] mt-1 font-medium ${pwConfirm === pwNew ? 'text-green-400' : 'text-red-400'}`}>
            {pwConfirm === pwNew ? '\u2713 Passwords match' : '\u2717 Passwords do not match'}
          </div>
        )}
      </div>

      {pwResult && (
        <div className={`flex items-start gap-2 px-3 py-2.5 rounded-lg text-xs ${pwResultCls}`}>
          {pwResult.ok ? <CheckCircle sx={{ fontSize: 13 }} className="mt-px shrink-0" /> : <ErrorOutline sx={{ fontSize: 13 }} className="mt-px shrink-0" />}
          {pwResult.msg}
        </div>
      )}

      <button onClick={onChangePassword} disabled={pwSaving || !pwCurrent || !pwNew || !pwConfirm} className="btn-primary w-full disabled:opacity-50">
        {pwSaving ? 'Updating\u2026' : 'Update Password'}
      </button>

      <div className="text-[11px] text-faint space-y-0.5 p-3 rounded-lg bg-surface border border-border">
        <div className="font-medium text-muted mb-1">Requirements</div>
        <div className={`flex items-center gap-1.5 ${pwHas8 ? 'text-green-400' : ''}`}>
          {pwHas8 ? '\u2713' : '\u00B7'} At least 8 characters
        </div>
        <div className={`flex items-center gap-1.5 ${pwHasUpper ? 'text-green-400' : ''}`}>
          {pwHasUpper ? '\u2713' : '\u00B7'} One uppercase letter
        </div>
        <div className={`flex items-center gap-1.5 ${pwHasLower ? 'text-green-400' : ''}`}>
          {pwHasLower ? '\u2713' : '\u00B7'} One lowercase letter
        </div>
        <div className={`flex items-center gap-1.5 ${pwHasDigit ? 'text-green-400' : ''}`}>
          {pwHasDigit ? '\u2713' : '\u00B7'} One number
        </div>
      </div>
    </div>
  )
}

function OllamaCatalogCard({
  m,
  pulling,
  ollamaSettingsDirty,
  systemRamGb,
  onDownload,
}: {
  m: {
    id: string
    label: string
    description: string
    uncensored: boolean
    large: boolean
    min_ram_gb: number
    size_gb: number
    installed: boolean
    warning?: string
  }
  pulling?: { pct: number; status: string }
  ollamaSettingsDirty: boolean
  systemRamGb: number | null
  onDownload: () => void
}) {
  const ramTooLow =
    m.large &&
    systemRamGb != null &&
    m.min_ram_gb > 0 &&
    systemRamGb < m.min_ram_gb - 0.5
  return (
    <div className="bg-overlay border border-border rounded-lg p-3 space-y-2">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-sm font-medium text-ink flex items-center gap-2">
            {m.label}
            {m.uncensored && (
              <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-accent/20 text-accent">
                Uncensored
              </span>
            )}
            {m.large && (
              <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-accent/20 text-accent">
                Large
              </span>
            )}
          </div>
          <div className="text-xs text-muted mt-0.5">{m.description}</div>
          <div className="text-xs text-faint mt-0.5">~{m.size_gb} GB</div>
          {m.warning && <div className="text-xs text-red-500 mt-1">{m.warning}</div>}
          {ramTooLow && (
            <div className="text-xs text-red-500 mt-1">
              This Mac has {systemRamGb} GB. This model needs {m.min_ram_gb} GB.
            </div>
          )}
        </div>
        <div className="shrink-0">
          {m.installed && !pulling ? (
            <span className="text-xs text-green-600">Installed</span>
          ) : pulling ? (
            <span className="text-xs text-muted">{pulling.pct}%</span>
          ) : (
            <button
              type="button"
              disabled={ollamaSettingsDirty || ramTooLow}
              onClick={onDownload}
              title={m.warning || undefined}
              className="btn-primary px-3 py-1 text-xs disabled:opacity-50"
            >
              Download
            </button>
          )}
        </div>
      </div>
      {pulling && (
        <div className="h-1.5 bg-border rounded overflow-hidden">
          <div className="h-full bg-accent transition-all" style={{ width: `${pulling.pct}%` }} />
        </div>
      )}
      {pulling && <div className="text-[10px] text-faint truncate">{pulling.status}</div>}
    </div>
  )
}

// How long indexing takes depends on the Mac and the folder, so no number is promised here.
// The section shows an estimate from this Mac's own speed once indexing is running.
const SEMANTIC_INDEX_TIME_NOTE =
  'The first index of a large folder takes a while, longer on a slower Mac. It runs in the background and you can keep working.'

function SemanticSearchSection({
  baseUrl,
  ollamaSettingsDirty,
}: {
  baseUrl: string
  ollamaSettingsDirty: boolean
}) {
  const [s, setS] = useState<Awaited<ReturnType<typeof api.settings.semantic>> | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pull, setPull] = useState<{ pct: number; status: string } | undefined>()
  const aliveRef = useRef(true)
  const abortRef = useRef<AbortController | null>(null)
  const samplesRef = useRef<EtaSample[]>([])
  const [eta, setEta] = useState('')

  const load = useCallback(async () => {
    try {
      const r = await api.settings.semantic()
      if (aliveRef.current) {
        setS(r)
        setError('')
        const busy = r.repos.filter((x) => x.state === 'indexing')
        if (busy.length === 0) {
          samplesRef.current = []
          setEta('')
        } else {
          const done = busy.reduce((n, x) => n + x.indexed, 0)
          const left = busy.reduce((n, x) => n + Math.max(0, x.todo - x.indexed), 0)
          samplesRef.current = pushSample(samplesRef.current, Date.now(), done)
          setEta(etaText(etaMinutes(samplesRef.current, left)))
        }
      }
    } catch (e: any) {
      if (aliveRef.current) setError(e?.message || String(e))
    }
  }, [])

  useEffect(() => {
    aliveRef.current = true
    load()
    return () => {
      aliveRef.current = false
      abortRef.current?.abort()
    }
  }, [load])

  const indexing = !!s?.repos.some((r) => r.state === 'indexing')
  useEffect(() => {
    if (!indexing) return
    const t = window.setInterval(load, 3000)
    return () => window.clearInterval(t)
  }, [indexing, load])

  const toggle = async (enabled: boolean) => {
    setBusy(true)
    setError('')
    try {
      const r = await api.settings.setSemantic(enabled)
      if (aliveRef.current) setS(r)
    } catch (e: any) {
      if (aliveRef.current) setError(e?.message || String(e))
    } finally {
      if (aliveRef.current) setBusy(false)
    }
  }

  const startDownload = async () => {
    if (!s) return
    setError('')
    const ac = new AbortController()
    abortRef.current = ac
    const layers: Record<string, { total: number; completed: number }> = {}
    setPull({ pct: 0, status: 'Starting…' })
    try {
      await api.settings.ollamaPull(
        s.model,
        baseUrl,
        (evt) => {
          if (!aliveRef.current) return
          if (evt.digest && evt.total != null && evt.completed != null) {
            layers[evt.digest] = { total: evt.total, completed: evt.completed }
            const main = Object.values(layers).reduce(
              (best, cur) => (cur.total > best.total ? cur : best),
              { total: 0, completed: 0 },
            )
            const pct = main.total > 0 ? Math.round((100 * main.completed) / main.total) : 0
            setPull({ pct: evt.status === 'success' ? 100 : pct, status: evt.status })
          } else {
            setPull((p) => ({ pct: evt.status === 'success' ? 100 : p?.pct ?? 0, status: evt.status }))
          }
        },
        ac.signal,
      )
      await load()
    } catch (e: any) {
      if (e?.name !== 'AbortError' && aliveRef.current) setError(e?.message || String(e))
    } finally {
      abortRef.current = null
      if (aliveRef.current) setPull(undefined)
    }
  }

  const stateText = (r: { state: string; indexed: number; todo: number; chunks: number }) => {
    if (r.state === 'indexing') return `Indexing ${r.indexed} of ${r.todo} files`
    if (r.state === 'ready') return `Ready, ${r.chunks} chunks`
    if (r.state === 'error') return 'Stopped. The embedding model did not answer.'
    return 'Not indexed yet'
  }

  return (
    <div className="space-y-3">
      <label className="flex items-start gap-3 cursor-pointer group">
        <input
          type="checkbox"
          checked={!!s?.enabled}
          disabled={!s || busy}
          onChange={(e) => toggle(e.target.checked)}
          className="mt-0.5 accent-accent"
        />
        <div>
          <div className="text-sm font-medium text-ink">Semantic code search</div>
          <div className="text-xs text-muted mt-0.5">
            Lets the agent find code by meaning, such as &ldquo;where do we retry failed payments&rdquo;, when it does
            not know what anything is called. Your code is turned into numbers by a small model running on this Mac
            through the Ollama app that ships with SurgicalAI. It never leaves this Mac.
            {s ? ` One-time download of about ${s.size_gb} GB.` : ''} {SEMANTIC_INDEX_TIME_NOTE}
          </div>
        </div>
      </label>

      {error && <div className="text-xs text-red-500">{error}</div>}

      {s?.enabled && !s.ollama_reachable && (
        <div className="text-xs text-muted">
          Ollama is not answering. Open the Ollama app on this Mac. Stay on the SurgicalAI page.
        </div>
      )}

      {s?.enabled && s.ollama_reachable && !s.installed && (
        <>
          {ollamaSettingsDirty && (
            <div className="text-xs text-muted">Save settings first to download models.</div>
          )}
          <OllamaCatalogCard
            m={{
              id: s.model,
              label: s.label,
              description: 'Finds code by meaning. Runs on this Mac.',
              uncensored: false,
              large: false,
              min_ram_gb: 0,
              size_gb: s.size_gb,
              installed: s.installed,
            }}
            pulling={pull}
            ollamaSettingsDirty={ollamaSettingsDirty}
            systemRamGb={null}
            onDownload={startDownload}
          />
          <div className="text-xs text-faint">Closing Settings pauses the download. Download again to resume.</div>
        </>
      )}

      {s?.enabled && s.repos.length > 0 && (
        <div className="space-y-1">
          {s.repos.map((r) => (
            <div key={r.id} className="flex items-center justify-between gap-3 text-xs">
              <span className="text-ink truncate">{r.name}</span>
              <span className="text-muted shrink-0">{stateText(r)}</span>
            </div>
          ))}
          {eta && <div className="text-xs text-faint">Estimate from this Mac&apos;s speed: {eta}.</div>}
        </div>
      )}
    </div>
  )
}

function OfflineModeHelp() {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const [pinned, setPinned] = useState(false)
  const [dismissed, setDismissed] = useState(false)
  const open = !dismissed && (hovered || focused || pinned)
  useEffect(() => {
    if (!open) return
    function dismissOnEscape(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        setDismissed(true)
        setPinned(false)
      }
    }
    window.addEventListener('keydown', dismissOnEscape)
    return () => window.removeEventListener('keydown', dismissOnEscape)
  }, [open])
  return (
    <div onPointerEnter={(e) => { if (e.pointerType !== 'touch') { setHovered(true); setDismissed(false) } }} onPointerLeave={() => setHovered(false)}>
      <div className="flex items-start gap-2.5">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-border bg-surface text-muted"><Memory sx={{ fontSize: 17 }} /></span>
        <div>
          <div className="flex items-center gap-1.5">
            <h3 className="text-sm font-bold text-ink">Offline Mode</h3>
            <button type="button" aria-label="How offline mode works" aria-expanded={open} aria-controls="settings-offline-help"
              onFocus={(e) => { if (e.currentTarget.matches(':focus-visible')) { setFocused(true); setDismissed(false) } }}
              onBlur={() => setFocused(false)}
              onClick={() => { setDismissed(pinned); setPinned(!pinned) }}
              className="grid size-7 place-items-center rounded-md border border-accent/30 bg-accent/10 text-accent hover:bg-accent/20 focus-visible:ring-2 focus-visible:ring-accent max-sm:size-9">
              <InfoOutlined sx={{ fontSize: 16 }} />
            </button>
          </div>
          <div className="mt-0.5 text-xs text-muted">Chat with a model running on this Mac, via Ollama</div>
        </div>
      </div>
      <div
        id="settings-offline-help" role="region" aria-labelledby="settings-offline-help-title" hidden={!open}
        className="mt-2.5 space-y-2 rounded-lg border border-accent/25 bg-base/70 p-3 text-xs leading-relaxed text-muted"
      >
        <p id="settings-offline-help-title" className="font-semibold text-ink">How to run a local model</p>
        <ol className="list-decimal pl-4 space-y-1">
          <li>Turn on offline mode.</li>
          <li>
            Leave the Ollama URL as the loopback address already in the field, unless Ollama is on another port.
            SurgicalAI keeps running at the same page you opened. The app reaches Ollama on this Mac by itself.
          </li>
          <li>Save Settings, then download a model below if it is not installed yet.</li>
          <li>In the chat model picker, choose the model. That choice is what runs.</li>
        </ol>
        <p>
          <span className="text-ink">Qwen2.5-Coder 7B</span> is the fast code model.
          {' '}<span className="text-ink">Qwen3 14B Uncensored</span> is the general model with the usual refusals removed. It can still refuse sometimes. About 10.5 GB to download, and about 12 GB of GPU memory while chatting.
        </p>
        <p>
          The Model box is only the fallback. With offline mode on, a cloud model left selected does not run — chats use that fallback, which starts as Qwen2.5-Coder 7B.
        </p>
        <p>
          To use a cloud model again, turn offline mode off and pick that model in the chat picker.
        </p>
        <p>
          <span className="text-ink">What stays on this Mac:</span> your local model writes the replies, summarizes long
          chats and updates Your memory. Cloud models do not see the memory it writes, or recall a chat that used
          offline mode when you start another chat. The app does not check Anthropic credits.
        </p>
        <p>
          <span className="text-ink">What can still go out:</span> Resume, and Build with a small local model, use a
          cloud model after you confirm. The large models below Build on this Mac. Continuing an offline chat on a cloud model sends its history and summaries. Turn off any cloud run
          already in progress yourself; switching offline on does not stop it. A save that fails can send that
          file&apos;s code to Claude. Features you open that use an online service, such as GitHub, still do. While
          offline mode is on, the Mac app checks for updates only when you choose Help, Check for Updates.
        </p>
        <p>
          <span className="text-ink">Qwen3.8 27B</span>, <span className="text-ink">Muse Glimmer 1.5 30B</span> and
          {' '}<span className="text-ink">Qwen4 35B-A3B</span> are optional large models for Macs with 32 GB of memory or
          more (about 18, 19 and 37 GB to download). Qwen4 is very slow on a 32 GB Mac. Download them under Large
          models below; other Qwen4 downloads run as plain chat.
        </p>
        <p>
          All three can read your attached files, images and the open folder, work with spreadsheets, search file
          history and saved plans, draw diagrams, and ask to take a screenshot of SurgicalAI.
        </p>
        <p>
          In Edit mode they can propose file changes, and after you approve a card they can run commands, start
          processes such as a dev server, and use git add, commit, branch, stash and switch. Commands run in a sandbox
          with no internet. They cannot push, fetch or install from the network. Processes and git changes need the
          app running on macOS, not Docker.
        </p>
        <p>
          If Browser agent tools are on in Settings, they can use a separate browser window that only opens pages
          served by this Mac.
        </p>
        <p>
          Qwen2.5-Coder 7B and Qwen3 14B Uncensored can only read: attached files, the open folder, history and saved
          plans. They cannot run commands or change anything.
        </p>
        <p>
          Asking to change an attached file rewrites the chat&apos;s copy, which you can undo. Your folder is not touched.
        </p>
        <p>
          Large models reply slowly and stay loaded for 30 minutes after a reply, using a large share of your Mac&apos;s
          memory.
        </p>
        <p>
          Agent mode and multi-step tasks are not available offline. Closing Settings pauses a download; press Download again to resume.
        </p>
      </div>
    </div>
  )
}

function ModelCardHeading({ icon, title, subtitle, accent }: { icon: React.ReactNode; title: string; subtitle: string; accent?: boolean }) {
  return (
    <div className="flex items-start gap-2.5">
      <span className={`grid size-8 shrink-0 place-items-center rounded-lg border ${accent ? 'border-accent/30 bg-accent/10 text-accent' : 'border-border bg-surface text-muted'}`}>{icon}</span>
      <div className="min-w-0">
        <h3 className="text-sm font-bold text-ink">{title}</h3>
        <p className="mt-0.5 text-xs leading-relaxed text-muted">{subtitle}</p>
      </div>
    </div>
  )
}

type ModelOption = { value: string; label: string; description?: string; cost?: string; disabled?: boolean }

function ModelOptionText({ option }: { option?: ModelOption }) {
  if (!option) return <span className="text-sm text-muted">No models available</span>
  return (
    <span className="flex w-full min-w-0 items-center justify-between gap-3">
      <span className="min-w-0 whitespace-normal [overflow-wrap:anywhere]">
        <span className="block text-sm font-semibold text-ink">{option.label}</span>
        {option.description && <span className="mt-0.5 block text-xs leading-snug text-muted">{option.description}</span>}
      </span>
      {option.cost && <span className="shrink-0 rounded-md border border-border bg-overlay px-1.5 py-0.5 text-[11px] font-semibold text-muted" aria-label={`Cost tier ${option.cost}`}>{option.cost}</span>}
    </span>
  )
}

function SettingsModelSelect({ value, onChange, options }: { value: string; onChange: (value: string) => void; options: ModelOption[] }) {
  // Match the native select's visual fallback without writing it to settings.
  const shown = options.find(option => option.value === value) ?? options.find(option => !option.disabled)
  return (
    <MuiSelect<string> fullWidth displayEmpty labelId="settings-model-label" value={shown?.value ?? ''}
      onChange={event => onChange(event.target.value)} renderValue={() => <ModelOptionText option={shown} />}
      sx={{
        bgcolor: 'rgb(var(--c-base))', color: 'rgb(var(--c-ink))', borderRadius: '8px',
        '& .MuiSelect-select': { padding: '8px 32px 8px 12px', minHeight: '39px', display: 'flex', alignItems: 'center' },
        '& .MuiOutlinedInput-notchedOutline': { borderColor: 'rgb(var(--c-border))' },
        '&:hover .MuiOutlinedInput-notchedOutline, &.Mui-focused .MuiOutlinedInput-notchedOutline': { borderColor: 'rgb(var(--c-accent))' },
        '& .MuiSelect-icon': { color: 'rgb(var(--c-muted))' },
      }}
      MenuProps={{
        PaperProps: { sx: {
          bgcolor: 'rgb(var(--c-surface))', color: 'rgb(var(--c-ink))',
          border: '1px solid rgb(var(--c-border))', borderRadius: '8px', maxHeight: 'min(55dvh, 380px)', maxWidth: 'min(560px, calc(100vw - 32px))',
          '& .MuiMenuItem-root': { mx: 0.5, borderRadius: '6px', padding: '8px' },
          '& .MuiMenuItem-root.Mui-selected': { bgcolor: 'rgb(var(--c-accent) / .13)' },
          '& .MuiMenuItem-root:hover, & .MuiMenuItem-root.Mui-focusVisible': { bgcolor: 'rgb(var(--c-accent) / .19)' },
        } },
      }}>
      {options.map(option => <MenuItem key={option.value} value={option.value} disabled={option.disabled}><ModelOptionText option={option} /></MenuItem>)}
    </MuiSelect>
  )
}

function SectionHeader({ title, subtitle }: { title: string; subtitle?: string }) {
  return (
    <div className="mb-1">
      <div className="text-sm font-bold text-ink">{title}</div>
      {subtitle && <div className="text-xs text-muted mt-0.5">{subtitle}</div>}
    </div>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-xs text-muted mb-1.5 font-medium">{label}</div>
      {children}
    </div>
  )
}

function Select({ id, value, onChange, options }: { id?: string; value: string; onChange: (v: string) => void; options: { value: string; label: string; disabled?: boolean }[] }) {
  return (
    <select
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="input"
    >
      {options.map((o) => <option key={o.value} value={o.value} disabled={o.disabled}>{o.label}</option>)}
    </select>
  )
}


// ── Debug Logs Panel ──────────────────────────────────────────────────────────

interface LogEvent {
  ts: string
  event: string
  session_id?: string
  [key: string]: any
}

const EVENT_COLORS: Record<string, string> = {
  file_context_built:        'text-blue-400',
  search_requested:          'text-yellow-400',
  search_results_returned:   'text-green-400',
  edit_blocks_collected:     'text-purple-400',
  snippet_apply_failed:      'text-red-400',
  correction_prompt_sent:    'text-orange-400',
  correction_response:       'text-cyan-400',
}

function DebugLogsPanel() {
  const [events, setEvents] = useState<LogEvent[]>([])
  const [loading, setLoading] = useState(false)
  const [expanded, setExpanded] = useState<number | null>(null)
  const [filter, setFilter] = useState<string>('all')
  const [autoRefresh, setAutoRefresh] = useState(false)
  const [sessionFilter, setSessionFilter] = useState('')
  const [userFilter, setUserFilter] = useState('')
  const [totalCount, setTotalCount] = useState(0)
  const [filteredCount, setFilteredCount] = useState(0)
  const [copied, setCopied] = useState(false)
  const [includeDebug, setIncludeDebug] = useState(false)
  const [writer, setWriter] = useState<{ dropped_full?: number; failed_batches?: number; failed_rows?: number } | null>(null)
  const { token } = useAuthStore()
  const { activeSessions } = useAppStore()

  useEffect(() => {
    if (activeSessions && !sessionFilter) {
      setSessionFilter(activeSessions)
    }
  }, [activeSessions])

  const BASE_URL = (import.meta.env.VITE_API_URL ?? '') + '/api'

  const load = async () => {
    setLoading(true)
    try {
      const params = new URLSearchParams(debugLogQuery({ sessionId: sessionFilter, userId: userFilter, includeDebug }))
      params.set('last', '5000')
      const res = await fetch(`${BASE_URL}/debug/pipeline-log?${params}`, {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json()
      const all: LogEvent[] = data.events || []
      // The server total, not what was returned: the viewer used to show the
      // returned count as the total, so a long session read "500 of 500".
      setTotalCount(typeof data.total === 'number' ? data.total : all.length)
      setWriter(data.writer || null)
      const filtered = filter === 'all' ? all : all.filter(e => e.event === filter)
      setFilteredCount(filtered.length)
      setEvents(filtered)
    } catch (e: any) {
      toast.error('Failed to load debug logs', e.message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [filter, sessionFilter, userFilter, includeDebug])

  useEffect(() => {
    if (!autoRefresh) return
    const id = setInterval(load, 5000)
    return () => clearInterval(id)
  }, [autoRefresh, filter, sessionFilter, userFilter])

  const handleClear = async () => {
    if (!confirm('Clear all pipeline debug logs?')) return
    try {
      await fetch(`${BASE_URL}/debug/pipeline-log`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      setEvents([])
      setTotalCount(0)
      setFilteredCount(0)
      toast.success('Debug logs cleared')
    } catch (e: any) {
      toast.error('Failed to clear logs', e.message)
    }
  }

  // Download in the app: fetch with the Authorization header, then save the
  // blob. window.open sent this to the system browser (and put the token in the URL).
  const handleDownload = async () => {
    const started = Date.now()
    try {
      const { filename } = await downloadDebugLog(
        {
          fetch: (url, init) => fetch(url, init),
          baseUrl: BASE_URL,
          token,
          save: saveBlob,
        },
        { sessionId: sessionFilter, userId: userFilter, includeDebug },
      )
      clientLog('debug_export_result', { ok: true, filename, ms: Date.now() - started }, sessionFilter.trim())
    } catch (e: any) {
      clientLog('debug_export_result', { ok: false, error: String(e?.message || e).slice(0, 120), ms: Date.now() - started }, sessionFilter.trim())
      toast.error('Download failed', e?.message || 'Could not download the log')
    }
  }

  const handleCopy = async () => {
    const text = events.map(e => JSON.stringify(e)).join('\n')
    await navigator.clipboard.writeText(text)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const eventTypes = ['all', ...Array.from(new Set(events.map(e => e.event)))]

  return (
    <div className="flex flex-col gap-3 h-full">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div>
          <div className="text-sm font-bold text-ink">Pipeline Debug Logs</div>
          <div className="text-xs text-muted">
            {filteredCount} shown of {totalCount} events{totalCount > filteredCount ? ' (Download has them all)' : ''}
          </div>
          {writer && ((writer.dropped_full || 0) + (writer.failed_batches || 0) + (writer.failed_rows || 0)) > 0 && (
            <div className="text-xs text-warning">
              Some events were lost by the log writer: {writer.dropped_full || 0} dropped, {writer.failed_batches || 0} failed writes.
            </div>
          )}
        </div>
        <div className="flex gap-1.5 flex-wrap">
          <button onClick={load} disabled={loading} className="btn-ghost border border-border text-xs px-2.5 py-1.5">
            {loading ? '\u2026' : '\u21bb Refresh'}
          </button>
          <button
            onClick={() => setAutoRefresh(v => !v)}
            className={`text-xs px-2.5 py-1.5 rounded border transition-colors ${
              autoRefresh ? 'bg-accent/20 border-accent text-accent' : 'border-border text-muted hover:text-ink'
            }`}
          >
            {autoRefresh ? 'Auto \u25a0' : 'Auto \u25b6'}
          </button>
          <button onClick={handleCopy} className="btn-ghost border border-border text-xs px-2.5 py-1.5">
            {copied ? '\u2713 Copied' : 'Copy'}
          </button>
          <button
            onClick={() => setIncludeDebug(v => !v)}
            className={`text-xs px-2.5 py-1.5 rounded border transition-colors ${
              includeDebug ? 'bg-accent/20 border-accent text-accent' : 'border-border text-muted hover:text-ink'
            }`}
            title="Show chatty low-level events that are hidden by default"
          >
            Debug events
          </button>
          <button onClick={() => { void handleDownload() }} className="btn-ghost border border-border text-xs px-2.5 py-1.5">
            \u2193 Download
          </button>
          <button onClick={handleClear} className="text-xs px-2.5 py-1.5 rounded border border-red-500/30 text-red-400 hover:bg-red-500/10 transition-colors">
            Clear
          </button>
        </div>
      </div>

      <div className="flex gap-2 flex-wrap">
        <input
          className="input flex-1 min-w-0 text-xs py-1"
          placeholder="Filter by session ID\u2026"
          value={sessionFilter}
          onChange={e => setSessionFilter(e.target.value)}
        />
        <input
          className="input flex-1 min-w-0 text-xs py-1"
          placeholder="Filter by user ID\u2026"
          value={userFilter}
          onChange={e => setUserFilter(e.target.value)}
        />
      </div>

      <div className="flex gap-1.5 flex-wrap">
        {eventTypes.map(t => (
          <button
            key={t}
            onClick={() => setFilter(t)}
            className={`text-[10px] px-2 py-0.5 rounded-full border transition-colors ${
              filter === t
                ? 'bg-accent/20 border-accent text-accent'
                : 'border-border text-faint hover:text-ink'
            }`}
          >
            {t}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto space-y-1 min-h-0">
        {events.length === 0 && !loading && (
          <div className="text-xs text-faint text-center py-8">
            No events yet. Run a chat prompt to see pipeline activity.
          </div>
        )}
        {events.map((ev, i) => (
          <div
            key={i}
            className="rounded-lg border border-border bg-surface-alt/30 overflow-hidden"
          >
            <button
              onClick={() => setExpanded(expanded === i ? null : i)}
              className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-overlay/50 transition-colors"
            >
              <span className={`text-[10px] font-mono font-semibold flex-1 truncate ${EVENT_COLORS[ev.event] || 'text-ink'}`}>
                {ev.event}
              </span>
              <span className="text-[10px] text-faint flex-shrink-0">
                {ev.ts ? new Date(ev.ts).toLocaleTimeString() : ''}
              </span>
              <span className="text-[10px] text-faint flex-shrink-0">{expanded === i ? '\u25b2' : '\u25bc'}</span>
            </button>
            {expanded === i && (
              <div className="px-3 pb-3 border-t border-border/40">
                <pre className="text-[10px] text-muted font-mono whitespace-pre-wrap break-all mt-2 max-h-64 overflow-y-auto">
                  {JSON.stringify(ev, null, 2)}
                </pre>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}
