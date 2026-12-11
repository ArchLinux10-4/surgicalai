import assert from 'node:assert/strict'
import test from 'node:test'
import { createCommandHandler } from '../src/commands.mjs'

function fakeTabs() {
  const calls = []
  const stub = new Proxy({}, {
    get(_t, prop) {
      if (prop === 'active') return 0
      return async (...args) => {
        calls.push([prop, args])
        return prop === 'capture' ? { data: 'x' } : undefined
      }
    },
  })
  return { tabs: stub, calls }
}

test('commands map to tab methods', async () => {
  const { tabs, calls } = fakeTabs()
  const run = createCommandHandler(tabs)
  await run('navigate', { url: 'https://a' })
  await run('setPick', { on: true })
  await run('capture', {})
  assert.deepEqual(calls.map((c) => c[0]), ['navigate', 'setPick', 'capture'])
})

test('unknown command throws', async () => {
  const { tabs } = fakeTabs()
  const run = createCommandHandler(tabs)
  await assert.rejects(() => run('nope', {}), /Unknown command/)
})

test('evaluate wraps the value in an object the bridge can carry', async () => {
  const tabs = {
    active: 0,
    evaluate: async (expression, index) => `ran:${expression}:${index}`,
  }
  const run = createCommandHandler(tabs)
  assert.deepEqual(await run('evaluate', { expression: '1+1' }), { value: 'ran:1+1:0' })
  assert.deepEqual(await run('evaluate', { expression: 'x', tab: 2 }), { value: 'ran:x:2' })
})