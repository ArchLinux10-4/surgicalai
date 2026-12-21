import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { buildQARetryReportText } from './qaRetryReport.ts'

const change = {
  id: 'a74fccfd-6c55',
  symbol: { name: 'maybe_title_chat' },
  qa_result: { verdict: 'blocked', qa_score: 4, summary: 'CHAT_USER_COLUMN is not defined', block_sources: ['llm'] },
}

describe('buildQARetryReportText', () => {
  it('keeps the exact prefix the backend and chat panel detect', () => {
    const text = buildQARetryReportText('backend/services/chat_titles.py', change)
    assert.match(text, /^QA failed for maybe_title_chat in backend\/services\/chat_titles\.py \(verdict: blocked, score: 4\/10\)\. Please fix it\./)
    assert.ok(/^\s*QA failed for\b/i.test(text))
  })

  it('adds the change id and the state of the other changes after the QA text', () => {
    const text = buildQARetryReportText('f.py', change, {
      siblings: [{ symbol: 'region', state: 'applied' }, { symbol: 'const', state: 'applied' }, { symbol: 'doc', state: 'applied' }],
    })
    assert.match(text, /Change id: a74fccfd-6c55/)
    assert.match(text, /3 of 4 total are already applied on disk/)
    assert.match(text, /- region: applied/)
    assert.ok(text.indexOf('Summary:') < text.indexOf('Change id:'))
  })

  it('is unchanged in shape when no siblings are given', () => {
    const text = buildQARetryReportText('f.py', { ...change, id: undefined })
    assert.ok(!text.includes('Change id:') && !text.includes('Other changes'))
  })
})
