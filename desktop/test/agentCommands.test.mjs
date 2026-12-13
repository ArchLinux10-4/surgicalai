import assert from 'node:assert/strict'
import test from 'node:test'
import { createAgentCommands } from '../src/agentCommands.mjs'
import { createCommandHandler } from '../src/commands.mjs'

function fakeTabs({ attached = true, reply } = {}) {
  const sent = []
  const debuggerStub = {
    isAttached: () => attached,
    sendCommand: async (method, params) => {
      sent.push([method, params])
      return reply ? reply(method, params) : {}
    },
  }
  return { tabs: { active: 0, tabs: [{ view: { webContents: { debugger: debuggerStub } } }] }, sent }
}

test('agentEval returns { value }', async () => {
  const { tabs, sent } = fakeTabs({ reply: () => ({ result: { value: { a: 1 } } }) })
  const out = await createAgentCommands(tabs).get('agentEval')({ expression: '1', timeout_ms: 500 })
  assert.deepEqual(out, { value: { a: 1 } })
  assert.equal(sent[0][1].awaitPromise, true)
  assert.equal(sent[0][1].returnByValue, true)
})

test('agentEval maps an exception to { error }', async () => {
  const { tabs } = fakeTabs({ reply: () => ({ exceptionDetails: { text: 'boom', exception: { description: 'Error: boom' } } }) })
  const out = await createAgentCommands(tabs).get('agentEval')({ expression: 'x' })
  assert.deepEqual(out, { error: 'Error: boom' })
})

test('agentEval of undefined returns { value: null }', async () => {
  const { tabs } = fakeTabs({ reply: () => ({ result: {} }) })
  assert.deepEqual(await createAgentCommands(tabs).get('agentEval')({ expression: 'undefined' }), { value: null })
})

test('click sends moved, pressed, released', async () => {
  const { tabs, sent } = fakeTabs()
  await createAgentCommands(tabs).get('agentInput')({ kind: 'click', x: 10, y: 20 })
  assert.deepEqual(sent.map((s) => s[1].type), ['mouseMoved', 'mousePressed', 'mouseReleased'])
})

test('double click sends two press/release pairs', async () => {
  const { tabs, sent } = fakeTabs()
  await createAgentCommands(tabs).get('agentInput')({ kind: 'click', x: 1, y: 2, count: 2 })
  assert.equal(sent.filter((s) => s[1].type === 'mousePressed').length, 2)
  assert.equal(sent.at(-1)[1].clickCount, 2)
})

test('key sends keyDown with text then keyUp', async () => {
  const { tabs, sent } = fakeTabs()
  await createAgentCommands(tabs).get('agentInput')({ kind: 'key', key: 'Enter', code: 'Enter', vk: 13, text: '\r' })
  const keys = sent.filter((s) => s[0] === 'Input.dispatchKeyEvent')
  assert.equal(keys[0][1].type, 'keyDown')
  assert.equal(keys[0][1].text, '\r')
  assert.equal(keys[1][1].type, 'keyUp')
  assert.equal(keys[1][1].text, undefined)
  // focus emulation wraps the dispatch and is switched off again
  assert.deepEqual(
    sent.filter((s) => s[0] === 'Emulation.setFocusEmulationEnabled').map((s) => s[1].enabled),
    [true, false],
  )
  assert.equal(sent[0][0], 'Emulation.setFocusEmulationEnabled')
})

test('text uses insertText', async () => {
  const { tabs, sent } = fakeTabs()
  await createAgentCommands(tabs).get('agentInput')({ kind: 'text', text: 'hi' })
  assert.deepEqual(sent[0], ['Input.insertText', { text: 'hi' }])
})

test('a detached debugger throws NOT_RUNNING', async () => {
  const { tabs } = fakeTabs({ attached: false })
  await assert.rejects(() => createAgentCommands(tabs).get('agentInput')({ kind: 'text', text: 'x' }), /NOT_RUNNING/)
})

test('unknown input kind throws', async () => {
  const { tabs } = fakeTabs()
  await assert.rejects(() => createAgentCommands(tabs).get('agentInput')({ kind: 'drag' }), /Unknown agent input/)
})

test('the command handler delegates agent commands and still rejects unknown ones', async () => {
  const { tabs } = fakeTabs({ reply: () => ({ result: { value: 7 } }) })
  const run = createCommandHandler(tabs)
  assert.deepEqual(await run('agentEval', { expression: '7' }), { value: 7 })
  await assert.rejects(() => run('constructor', {}), /Unknown command/)
  await assert.rejects(() => run('nope', {}), /Unknown command/)
})

test('zero tabs throws NOT_RUNNING (agent sees this after session tear-down)', async () => {
  const tabs = { active: 0, tabs: [] }
  await assert.rejects(
    () => createAgentCommands(tabs).get('agentEval')({ expression: '1' }),
    /NOT_RUNNING/,
  )
})
