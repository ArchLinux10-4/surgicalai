import assert from 'node:assert/strict'
import { test } from 'node:test'
import { formatPercent, formatTokens } from './contextUsage.ts'
import { appendPickedElementsContext } from './pickedElementsContext.ts'
import { serializePastedBlocks } from './pastedBlocks.ts'
import type { PickedElementRef } from '../stores/appStore.ts'

test('formatTokens', () => {
  assert.equal(formatTokens(12), '12')
  assert.equal(formatTokens(60400), '60.4K')
  assert.equal(formatTokens(500000), '500K')
  assert.equal(formatTokens(1_050_000), '1.1M')
})

test('formatPercent', () => {
  assert.equal(formatPercent(12.1), '12%')
  assert.equal(formatPercent(0.5), '0.5%')
})

test('appendPickedElementsContext shared with Send', () => {
  const el: PickedElementRef = {
    id: '1',
    tag: 'div',
    elId: 'hero',
    className: null,
    text: 'Hello',
    outerHTML: '<div id="hero">Hello</div>',
    pageUrl: 'https://example.com',
  }
  const typed = 'fix this'
  const composed = serializePastedBlocks(
    appendPickedElementsContext(typed, [el], []),
    [],
  )
  assert.ok(composed.includes('fix this'))
  assert.ok(composed.includes('PICKED_ELEMENTS_CONTEXT'))
  assert.ok(composed.includes('<div id="hero">Hello</div>'))
})
