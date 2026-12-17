export interface SessionCostModelRow {
  model: string
  provider: string
  calls: number
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  output_tokens: number
  cost_usd: string
  estimated: boolean
  unpriced_calls: number
}

export interface SessionCost {
  total_usd: string
  estimated: boolean
  unpriced_calls: number
  calls: number
  only_free: boolean
  tracking_started_at: string
  by_model: SessionCostModelRow[]
  by_purpose: { purpose: string; cost_usd: string; input_tokens?: number; output_tokens?: number; estimated?: boolean }[]
}

export function formatUsd(amount: string, estimated: boolean): string {
  if (!amount || amount === '0.0000') return estimated ? '~$0.00' : '$0.00'
  const n = Number.parseFloat(amount)
  if (Number.isNaN(n)) return estimated ? '~?' : '?'
  if (n > 0 && n < 0.01) return `${estimated ? '~' : ''}<$0.01`
  const prefix = estimated ? '~' : ''
  return `${prefix}$${n.toFixed(n >= 1 ? 2 : 4)}`
}

export function unpricedLabel(n: number): string {
  if (n <= 0) return ''
  return `${n} call${n === 1 ? '' : 's'} not priced`
}