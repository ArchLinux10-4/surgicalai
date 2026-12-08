import test from 'node:test'
import assert from 'node:assert/strict'
import {
  applyHidden,
  hideModel,
  parseHiddenModels,
  readHiddenModels,
  showModel,
  writeHiddenModels,
  HIDDEN_MODELS_KEY,
} from './hiddenModels.ts'

const CATALOG = [
  { id: 'gpt-5.5', name: 'GPT-5.5' },
  { id: 'claude-sonnet-5', name: 'Claude Sonnet 5' },
  { id: 'grok-4.7', name: 'Grok 4.7' },
]

test('parseHiddenModels rejects garbage and non-strings', () => {
  assert.deepEqual(parseHiddenModels(null), [])
  assert.deepEqual(parseHiddenModels(''), [])
  assert.deepEqual(parseHiddenModels('not json'), [])
  assert.deepEqual(parseHiddenModels('{"a":1}'), [])
  assert.deepEqual(parseHiddenModels('[1, "ok", null]'), ['ok'])
  assert.deepEqual(parseHiddenModels('["a","a","b"]'), ['a', 'b'])
})

test('read and write round-trip via mock storage', () => {
  const store: Record<string, string> = {}
  const storage = {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => { store[k] = v },
  }
  writeHiddenModels(['gpt-5.5'], storage)
  assert.equal(store[HIDDEN_MODELS_KEY], '["gpt-5.5"]')
  assert.deepEqual(readHiddenModels(storage), ['gpt-5.5'])
})

test('hide then show round-trips', () => {
  let h = hideModel([], 'gpt-5.5', CATALOG)
  assert.deepEqual(h, ['gpt-5.5'])
  h = showModel(h, 'gpt-5.5')
  assert.deepEqual(h, [])
})

test('hide refuses when every catalog model would be hidden', () => {
  let h = hideModel([], 'gpt-5.5', CATALOG)
  h = hideModel(h, 'claude-sonnet-5', CATALOG)
  const before = hideModel(h, 'grok-4.7', CATALOG)
  assert.deepEqual(before, ['gpt-5.5', 'claude-sonnet-5'])
  assert.deepEqual(hideModel(before, 'grok-4.7', CATALOG), before)
})

test('hide current id allowed when another remains', () => {
  const h = hideModel([], 'gpt-5.5', CATALOG)
  assert.deepEqual(h, ['gpt-5.5'])
})

test('applyHidden keeps keepId and drops others unless showHidden', () => {
  const rows = CATALOG
  const hidden = ['claude-sonnet-5', 'grok-4.7']
  assert.deepEqual(
    applyHidden(rows, hidden, 'claude-sonnet-5', false).map((m) => m.id),
    ['gpt-5.5', 'claude-sonnet-5'],
  )
  assert.deepEqual(applyHidden(rows, hidden, '', false).map((m) => m.id), ['gpt-5.5'])
  assert.deepEqual(
    applyHidden(rows, hidden, 'claude-sonnet-5', true).map((m) => m.id),
    ['gpt-5.5', 'claude-sonnet-5', 'grok-4.7'],
  )
})