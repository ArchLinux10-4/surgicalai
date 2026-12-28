import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { newFileNotice } from './newFileNotice.ts'

describe('newFileNotice', () => {
  it('says nothing when no review ran or the file is safe', () => {
    for (const qa of [undefined, null, {}, { verdict: 'safe', summary: 'ok' }, { verdict: 'Safe' }]) {
      assert.equal(newFileNotice(qa), null)
    }
  })

  it('reports a skipped review', () => {
    assert.equal(newFileNotice({ verdict: 'skipped', summary: 'QA skipped: x' })?.text,
      'QA unavailable — this file was not reviewed.')
  })

  it('shows why a file is blocked, from every finding field', () => {
    const notice = newFileNotice({
      verdict: 'blocked', summary: 'Broken.',
      type_errors: ['t'], logic_errors: ['l'], import_issues: ['i'],
      completeness_issues: ['c'], plan_deviation: 'p', downstream_risks: ['d'],
    })
    assert.equal(notice?.tone, 'danger')
    assert.equal(notice?.text, 'Broken.')
    assert.deepEqual(notice?.findings, ['t', 'l', 'i', 'c', 'p', 'd'])
  })

  it('warns for any other verdict and ignores its case', () => {
    assert.equal(newFileNotice({ verdict: 'warning', summary: 's' })?.tone, 'warning')
    assert.equal(newFileNotice({ verdict: 'Blocked', summary: 's' })?.tone, 'danger')
    assert.equal(newFileNotice({ verdict: 'unsure', summary: 's' })?.tone, 'warning')
  })

  it('lists the findings of a partial review', () => {
    const blocked = newFileNotice({ verdict: 'blocked', omitted_chars: 10, summary: 'Partial QA: x', type_errors: ['t'] })
    assert.equal(blocked?.tone, 'danger')
    assert.deepEqual(blocked?.findings, ['t'])
    assert.equal(newFileNotice({ verdict: 'safe', omitted_chars: 10, summary: 'Partial QA: x' })?.text, 'Partial QA: x')
  })

  it('turns unexpected shapes into plain text', () => {
    const notice = newFileNotice({
      verdict: 'blocked', summary: { note: 'Broken.' },
      import_issues: [{ line: 1, issue: 'bad import' }, null, '', ['a', 'b']],
      type_errors: 'one string', logic_errors: ['one string'], completeness_issues: 7,
    })
    assert.equal(notice?.text, 'Broken.')
    assert.deepEqual(notice?.findings, ['one string', 'line 1: bad import', 'a; b', '7'])
  })

  it('limits the list and says how many are left', () => {
    const notice = newFileNotice({ verdict: 'blocked', summary: 's', type_errors: ['1', '2', '3', '4', '5', '6', '7', '8'] })
    assert.equal(notice?.findings.length, 6)
    assert.equal(notice?.more, 2)
  })

  it('says so when the reviewer gave no explanation', () => {
    assert.equal(newFileNotice({ verdict: 'blocked' })?.text, 'The reviewer flagged this file without an explanation.')
  })
})
