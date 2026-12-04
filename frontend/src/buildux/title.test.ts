import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { buildTitle } from './title.ts'

describe('buildTitle', () => {
  it('uses the first non-empty line and strips markdown', () => {
    assert.equal(buildTitle('\n\n## Update the **header**\nmore'), 'Update the header')
  })

  it('drops fenced code before choosing the line', () => {
    assert.equal(buildTitle('```ts\nconst x = 1\n```\nFix the button'), 'Fix the button')
  })

  it('truncates at a word boundary', () => {
    const title = buildTitle('one two three four five six seven eight nine ten eleven twelve thirteen fourteen')
    assert.ok(title.length <= 72)
    assert.equal(title.endsWith(' '), false)
    assert.match(title, /one two/)
    assert.equal(title.includes('fourteen'), false)
  })
})
