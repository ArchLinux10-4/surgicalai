/** What a reply did and did not propose. The reply text is streamed before the
 *  edits are resolved, so it can describe an edit that was dropped. */

type Result = {
  plan_review?: boolean
  failed_steps?: { filename: string; symbol: string }[]
  changes_by_file?: Record<string, unknown>
  new_files?: { filename: string }[]
}

export function failedStepsNotice(result: Result | null | undefined): { missing: string; proposed: string } | null {
  if (!result || result.plan_review || !result.failed_steps?.length) return null
  const missing = result.failed_steps.map(step => {
    const file = step.filename || 'the file'
    return step.symbol && step.symbol !== file ? `${step.symbol} in ${file}` : file
  })
  const proposed = [
    ...Object.keys(result.changes_by_file || {}),
    ...(result.new_files || []).map(f => f.filename),
  ]
  return {
    missing: [...new Set(missing)].join(', '),
    proposed: [...new Set(proposed)].join(', '),
  }
}

export function retryFailedStepsMessage(steps: { filename: string; symbol: string; reason: string }[]): string {
  return 'Retry the edit that was not applied:\n' + steps
    .map(s => `- ${s.symbol || 'the edit'} in ${s.filename || 'the file'}: ${s.reason}`)
    .join('\n')
}
