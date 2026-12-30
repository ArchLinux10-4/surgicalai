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
