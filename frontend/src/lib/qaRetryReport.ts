/**
 * Text sent to the agent when the user presses "Retry with QA".
 *
 * The first line must stay `QA failed for ...`: the backend (`_qa_retry`) and the chat panel both key on that
 * prefix to turn web research off for the retry. Everything the agent needs to act on the flagged change is
 * appended after it.
 */

export interface SiblingState {
  symbol: string
  state: string
}

export interface RetryContext {
  /** Other changes in the same file card, with their state (applied, pending, dismissed ...). */
  siblings?: SiblingState[]
}

export function buildQARetryReportText(filename: string, change: any, ctx: RetryContext = {}): string {
  const qa = change.qa_result || {}
  const symbol = change.symbol?.full_path || change.symbol?.name || 'this change'
  const lines: string[] = []
  lines.push(`QA failed for ${symbol} in ${filename} (verdict: ${qa.verdict || 'blocked'}, score: ${qa.qa_score ?? 'n/a'}/10). Please fix it.`)
  if (qa.summary) lines.push(`Summary: ${qa.summary}`)
  const bucket = (label: string, items?: string[]) => {
    if (items && items.length) lines.push(`${label}:\n` + items.map(i => `- ${i}`).join('\n'))
  }
  bucket('Type/compile errors', qa.type_errors)
  bucket('Import issues', qa.import_issues)
  bucket('Logic errors', qa.logic_errors)
  bucket('Downstream risks', qa.downstream_risks)
  if (qa.plan_deviation) lines.push(`Plan deviation: ${qa.plan_deviation}`)
  const sources = Array.isArray(qa.block_sources) ? qa.block_sources.filter(Boolean) : []
  if (sources.length) {
    lines.push(`Block sources: ${sources.join(', ')}${qa.machine_verified ? ' (machine-verified)' : ''}`)
  }
  if (change.id) lines.push(`Change id: ${change.id}`)
  const siblings = ctx.siblings || []
  if (siblings.length) {
    const applied = siblings.filter(s => s.state === 'applied').length
    lines.push(
      `Other changes in this file: ${applied} of ${siblings.length + 1} total are already applied on disk.\n` +
      siblings.map(s => `- ${s.symbol}: ${s.state}`).join('\n'),
    )
  }
  return lines.join('\n\n')
}
