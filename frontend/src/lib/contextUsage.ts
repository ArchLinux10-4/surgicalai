export type ContextUsageReport = {
  model: string
  window: number
  model_maximum?: number
  window_known: boolean
  reserved_reply: number
  usable?: number
  input_tokens: number | null
  percent_full: number | null
  scope: 'first_request' | 'last_usage' | null
  will_compact: boolean
  available: boolean
  reason: string
  hidden: boolean
  last_usage: {
    turn_id: string
    purpose: string
    model: string
    input_tokens: number
  } | null
  buckets: Array<{ name: string; tokens: number }>
  label: string
  source?: string
  warning?: string
}

/** Format token counts like Cursor: 60.4K / 500K */
export function formatTokens(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return '—'
  const v = Math.max(0, Math.round(n))
  if (v < 1000) return String(v)
  if (v < 1_000_000) {
    const k = v / 1000
    return `${k >= 100 ? Math.round(k) : (Math.round(k * 10) / 10)}K`
  }
  const m = v / 1_000_000
  return `${m >= 100 ? Math.round(m) : (Math.round(m * 10) / 10)}M`
}

export function formatPercent(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return '—'
  if (n < 10) return `${Math.round(n * 10) / 10}%`
  return `${Math.round(n)}%`
}

export const CONTEXT_USAGE_DEBOUNCE_MS = 700
