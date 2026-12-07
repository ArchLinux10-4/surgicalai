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