export const HIDDEN_MODELS_KEY = 'sai_hidden_models'

export function parseHiddenModels(raw: string | null): string[] {
  if (raw == null || raw === '') return []
  try {
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const out: string[] = []
    const seen = new Set<string>()
    for (const item of parsed) {
      if (typeof item !== 'string') continue
      const id = item.trim()
      if (!id || seen.has(id)) continue
      seen.add(id)
      out.push(id)
    }
    return out
  } catch {
    return []
  }
}

export function readHiddenModels(storage: Pick<Storage, 'getItem'> = localStorage): string[] {
  try {
    return parseHiddenModels(storage.getItem(HIDDEN_MODELS_KEY))
  } catch {
    return []
  }
}

export function writeHiddenModels(
  ids: string[],
  storage: Pick<Storage, 'setItem'> = localStorage,
): void {
  storage.setItem(HIDDEN_MODELS_KEY, JSON.stringify(ids))
}

export function hideModel(
  hidden: string[],
  id: string,
  models: { id: string }[],
): string[] {
  const trimmed = (id || '').trim()
  if (!trimmed || hidden.includes(trimmed)) return hidden
  const next = [...hidden, trimmed]
  const hiddenSet = new Set(next)
  const remaining = models.filter((m) => !hiddenSet.has(m.id))
  if (remaining.length === 0) return hidden
  return next
}

export function showModel(hidden: string[], id: string): string[] {
  const trimmed = (id || '').trim()
  if (!trimmed) return hidden
  return hidden.filter((h) => h !== trimmed)
}

export function applyHidden<T extends { id: string }>(
  models: T[],
  hidden: string[],
  keepId: string,
  showHidden: boolean,
): T[] {
  if (showHidden) return models
  if (!hidden.length) return models
  const hiddenSet = new Set(hidden)
  const keep = (keepId || '').trim()
  return models.filter((m) => m.id === keep || !hiddenSet.has(m.id))
}