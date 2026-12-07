import test from 'node:test'
import assert from 'node:assert/strict'
import { classifyKeyDown, modifierMask, normalizeUrl, normalizeWheel } from './input.ts'

test('normalizeUrl matches the address bar rules', () => {
  assert.equal(normalizeUrl('example.com/a'), 'https://example.com/a')
  assert.equal(normalizeUrl('localhost:5173/app'), 'http://localhost:5173/app')
  assert.equal(normalizeUrl('127.0.0.1:3000'), 'http://127.0.0.1:3000')
  assert.equal(normalizeUrl('https://already.dev'), 'https://already.dev')
  assert.equal(normalizeUrl('  '), '')
})

test('modifierMask uses the CDP bit order', () => {
  assert.equal(modifierMask({ altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }), 1)
  assert.equal(modifierMask({ altKey: false, ctrlKey: true, metaKey: false, shiftKey: false }), 2)
  assert.equal(modifierMask({ altKey: false, ctrlKey: false, metaKey: true, shiftKey: false }), 4)
  assert.equal(modifierMask({ altKey: false, ctrlKey: false, metaKey: false, shiftKey: true }), 8)
  assert.equal(modifierMask({ altKey: true, ctrlKey: false, metaKey: true, shiftKey: true }), 13)
})

test('normalizeWheel converts line and page modes to pixels', () => {
  assert.deepEqual(normalizeWheel({ deltaX: 0, deltaY: 1, deltaMode: 1 }, 800), { dx: 0, dy: 16 })
  assert.deepEqual(normalizeWheel({ deltaX: 0, deltaY: 1, deltaMode: 2 }, 800), { dx: 0, dy: 800 })
  assert.deepEqual(normalizeWheel({ deltaX: 3, deltaY: 4, deltaMode: 0 }, 800), { dx: 3, dy: 4 })
})

test('classifyKeyDown routes paste and editing shortcuts', () => {
  assert.equal(classifyKeyDown({ key: 'v', metaKey: true, ctrlKey: false, altKey: false, shiftKey: false }).kind, 'passthrough')
  assert.deepEqual(
    classifyKeyDown({ key: 'c', metaKey: true, ctrlKey: false, altKey: false, shiftKey: false }),
    { kind: 'copy', cut: false },
  )
  assert.deepEqual(
    classifyKeyDown({ key: 'a', metaKey: true, ctrlKey: false, altKey: false, shiftKey: false }),
    { kind: 'cdp', commands: ['selectAll'] },
  )
})
