/** What a new-file card says about its review.
 *
 * The reviewer model's JSON reaches the card unchecked, so every field is read
 * as an unknown value: a list may be a string, and an item may be an object.
 * Keep this file free of runtime imports; CI tests it without installing. */

export interface NewFileNotice {
  tone: 'danger' | 'warning'
  text: string
  findings: string[]
  /** Findings left out to keep the card short. */
  more: number
}

const MAX_FINDINGS = 6
const FINDING_FIELDS = [
  'type_errors', 'logic_errors', 'import_issues', 'completeness_issues',
  'plan_deviation', 'downstream_risks',
]

function asText(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number') return String(value)
  if (Array.isArray(value)) return value.map(asText).filter(Boolean).join('; ')
  if (!value || typeof value !== 'object') return ''
  return Object.entries(value)
    .map(([key, item]) => {
      const text = asText(item)
      return text && key === 'line' ? `line ${text}` : text
    })
    .filter(Boolean)
    .join(': ')
}

export function newFileNotice(qa: unknown): NewFileNotice | null {
  if (!qa || typeof qa !== 'object') return null
  const review = qa as Record<string, unknown>
  if (!Object.keys(review).length) return null

  const verdict = asText(review.verdict).toLowerCase()
  if (verdict === 'skipped') {
    return { tone: 'warning', text: 'QA unavailable — this file was not reviewed.', findings: [], more: 0 }
  }
  if (verdict === 'safe' && !review.omitted_chars) return null

  const text = asText(review.summary)
  const findings = [...new Set(
    FINDING_FIELDS
      .flatMap(field => {
        const value = review[field]
        return Array.isArray(value) ? value : [value]
      })
      .map(asText)
      .filter(finding => finding && finding !== text),
  )]

  return {
    tone: verdict === 'blocked' ? 'danger' : 'warning',
    text: text || (findings.length ? 'The reviewer flagged this file.' : 'The reviewer flagged this file without an explanation.'),
    findings: findings.slice(0, MAX_FINDINGS),
    more: Math.max(0, findings.length - MAX_FINDINGS),
  }
}
