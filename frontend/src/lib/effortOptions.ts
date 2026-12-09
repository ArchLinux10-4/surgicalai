/** Options for the Settings Effort select. No React and no path aliases: node:test imports this file directly. */

export interface EffortModel {
  id?: string
  effort_levels?: string[]
  effort_default?: string | null
}

export function effortOptions(model: EffortModel | undefined): { value: string; label: string }[] {
  const levels = model?.effort_levels
  if (!levels || levels.length === 0) return []
  const fallback = model?.effort_default
  const label = fallback ? `Default (${fallback[0].toUpperCase()}${fallback.slice(1)})` : 'Default (vendor)'
  return [
    { value: '', label },
    ...levels.map((level) => ({ value: level, label: level[0].toUpperCase() + level.slice(1) })),
  ]
}
