/** Same rule as backend `_should_use_ollama`. A saved cloud key does not turn this off. */
export function isOfflineSettings(settings: {
  architect_model?: string
  ollama_enabled?: boolean
  openai_api_key_set?: boolean
} | null | undefined): boolean {
  if (!settings) return false
  return !!(
    settings.architect_model?.startsWith('ollama:') ||
    settings.ollama_enabled
  )
}

/** True when the model an offline turn uses has tools: it can draft and build plans. */
export function isLargeLocalModel(
  settings: { architect_model?: string; ollama_enabled?: boolean; ollama_model?: string } | null | undefined,
  models: readonly { id: string; tools?: boolean }[],
): boolean {
  if (!settings || !isOfflineSettings(settings)) return false
  // Same pick as backend `resolve_offline_model`.
  const architect = settings.architect_model || ''
  const picked = architect.startsWith('ollama:') && architect.length > 'ollama:'.length
    ? architect
    : `ollama:${settings.ollama_model || 'qwen2.5-coder:7b'}`
  return models.some((m) => !!m.tools && m.id.toLowerCase() === picked.toLowerCase())
}

/** The mode a send actually uses. Offline has no Agent, and Plan needs a large model. */
export function degradeModeForOffline<M extends 'edit' | 'ask' | 'plan' | 'agent'>(
  mode: M, offline: boolean, canPlan = false,
): M | 'edit' | 'ask' {
  if (!offline) return mode
  if (mode === 'agent') return 'edit'
  if (mode === 'plan' && !canPlan) return 'ask'
  return mode
}

/** Build and Resume run on a cloud model. Offline, say so before anything is sent. */
export function allowCloudRun(
  settings: Parameters<typeof isOfflineSettings>[0],
  action: 'Build' | 'Resume' | 'Resume run',
): boolean {
  if (!isOfflineSettings(settings)) return true
  // An interrupted Agent run uses the picked model; a local one cannot run it.
  if (action === 'Resume run' && settings?.architect_model?.startsWith('ollama:')) {
    window.alert('Resume needs a cloud model. Turn offline mode off, pick a cloud model, then press Resume.')
    return false
  }
  const label = action === 'Build' ? 'Build' : 'Resume'
  const what = action === 'Build' ? 'this plan' : 'the saved work'
  return window.confirm(
    `Offline mode is on, but ${label} does not run on your local model. It sends ${what}, your files and chat history to a cloud provider. ${label} anyway?`,
  )
}

/** Offline, a diagram must not fetch anything: image shapes and CSS url() would. */
export function blockRemoteLoads(source: string): string {
  if (!/img\s*:|<img|<image|url\s*\(|themeCSS|!\[/i.test(source)) return source
  return source.replace(/(https?:)?\/\//gi, 'blocked:')
}
