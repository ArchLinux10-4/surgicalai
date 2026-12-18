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
