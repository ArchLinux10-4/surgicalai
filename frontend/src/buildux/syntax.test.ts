import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { tokenizeLine } from './syntax.ts'

describe('tokenizeLine', () => {
  it('tints keywords, strings, numbers, and comments by extension', () => {
    const js = tokenizeLine('const name = "ada" // hi', 'App.tsx')
    assert.equal(js[0].kind, 'keyword')
    assert.ok(js.some((token) => token.kind === 'string' && token.text === '"ada"'))
    assert.ok(js.some((token) => token.kind === 'comment'))
    const py = tokenizeLine('return 42  # done', 'app.py')
    assert.equal(py[0].kind, 'keyword')
    assert.ok(py.some((token) => token.kind === 'number' && token.text === '42'))
    assert.ok(py.some((token) => token.kind === 'comment' && token.text.startsWith('#')))
  })

  it('leaves unknown files as a single plain token', () => {
    assert.deepEqual(tokenizeLine('const x = 1', 'notes.txt'), [{ kind: 'plain', text: 'const x = 1' }])
  })
})
