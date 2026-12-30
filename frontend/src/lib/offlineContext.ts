// Context window picker for local models with a documented ceiling.
// A saved value of 0 means "use the model default".

const PRESETS = [32768, 65536, 131072, 262144, 524288, 1048576]

export type ContextModel = {
  id: string
  label: string
  aliases?: string[]
  max_ctx?: number
  ctx_min?: number
  ctx_safe_max?: number
}

/** The catalog entry for the local model in use, only if it offers the picker. */
export function contextPickerModel<T extends ContextModel>(
  models: T[] | undefined,
  form: { architect_model: string; ollama_model: string },
): T | undefined {
  const raw = form.architect_model.startsWith('ollama:')
    ? form.architect_model.slice('ollama:'.length)
    : form.ollama_model
  const name = raw.trim().toLowerCase()
  const found = models?.find((m) =>
    m.id.toLowerCase() === name || (m.aliases ?? []).some((alias) => alias.toLowerCase() === name),
  )
  return found?.max_ctx ? found : undefined
}

export function shownContext(chosen: number, model: ContextModel): number {
  return chosen || model.ctx_min || PRESETS[0]
}

/** Only a newly chosen window above the comfort cap has to be confirmed. */
export function contextNeedsConfirm(chosen: number, saved: number, model: ContextModel | undefined): boolean {
  if (!model || chosen === saved) return false
  return shownContext(chosen, model) > (model.ctx_safe_max ?? 0)
}

export function formatContext(tokens: number): string {
  if (tokens % 1048576 === 0) return `${tokens / 1048576}M`
  if (tokens % 1024 === 0) return `${tokens / 1024}K`
  return tokens.toLocaleString()
}

export function contextOptions(model: ContextModel, current: number) {
  const lo = model.ctx_min || PRESETS[0]
  const hi = model.max_ctx || 0
  const values = PRESETS.filter((tokens) => tokens >= lo && tokens <= hi)
  if (!values.includes(current)) values.push(current)
  return values.sort((a, b) => a - b).map((tokens) => ({
    value: String(tokens),
    label: tokens === lo ? `${formatContext(tokens)} (default)` : formatContext(tokens),
  }))
}
