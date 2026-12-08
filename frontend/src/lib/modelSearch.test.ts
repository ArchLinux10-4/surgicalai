import test from 'node:test'
import assert from 'node:assert/strict'
import { filterModels, type ModelSearchRow } from './modelSearch.ts'

const SAMPLE: ModelSearchRow[] = [
  { id: 'gpt-5.5', name: 'GPT-5.5', description: 'Prior GPT flagship' },
  { id: 'gpt-5.6-luna', name: 'GPT-5.6 Luna', description: 'Fast reasoning — 5× cheaper than Sol' },
  { id: 'claude-sonnet-5', name: 'Claude Sonnet 5', description: 'Best speed + intelligence balance' },
  { id: 'claude-haiku-5-5', name: 'Claude Haiku 5.5', description: 'Fastest — high-volume latency-sensitive work' },
  { id: 'grok-4.7', name: 'Grok 4.7', description: 'xAI recommended coding/agents' },
]

test('empty query keeps catalog order', () => {
  const out = filterModels(SAMPLE, '   ')
  assert.deepEqual(out.map((m) => m.id), SAMPLE.map((m) => m.id))
})

test('gpt55 matches gpt-5.5 as exact normalized hit', () => {
  const out = filterModels(SAMPLE, 'gpt55')
  assert.equal(out[0]?.id, 'gpt-5.5')
})

test('sonnet 5 matches Claude Sonnet name', () => {
  const out = filterModels(SAMPLE, 'sonnet 5')
  assert.ok(out.some((m) => m.id === 'claude-sonnet-5'))
})

test('g55 is a tight subsequence on gpt-5.5', () => {
  const out = filterModels(SAMPLE, 'g55')
  assert.equal(out[0]?.id, 'gpt-5.5')
})

test('single g does not return Claude-only models', () => {
  const out = filterModels(SAMPLE, 'g')
  assert.ok(out.some((m) => m.id.startsWith('gpt') || m.id.startsWith('grok')))
  assert.equal(out.some((m) => m.id.startsWith('claude')), false)
})

test('description word ranks below stronger id or name hits', () => {
  const out = filterModels(SAMPLE, 'fastest')
  assert.equal(out[0]?.id, 'claude-haiku-5-5')
})

test('luna finds GPT-5.6 Luna', () => {
  const out = filterModels(SAMPLE, 'luna')
  assert.equal(out[0]?.id, 'gpt-5.6-luna')
})

test('nonsense query returns empty', () => {
  assert.deepEqual(filterModels(SAMPLE, 'zzzz'), [])
})