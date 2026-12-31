import assert from 'node:assert/strict'
import test from 'node:test'
import { createAgentCommands } from '../src/agentCommands.mjs'
import { deviceParams, emulationParams, scaleRect } from '../src/pure.mjs'

test('deviceParams accepts only a scaled-down size', () => {
  assert.deepEqual(deviceParams({ width: 1280, height: 800, scale: 0.5 }), { width: 1280, height: 800, scale: 0.5 })
  for (const bad of [
    null, undefined, {}, { width: 1280, height: 800 }, { width: 1280, height: 800, scale: 1 },
    { width: 1280, height: 800, scale: 0 }, { width: 0, height: 800, scale: 0.5 },
    { width: 1280.5, height: 800, scale: 0.5 }, { width: 20000, height: 800, scale: 0.5 },
  ]) assert.equal(deviceParams(bad), null, JSON.stringify(bad))
})

test('emulationParams keeps the device pixel ratio and stays desktop', () => {
  assert.deepEqual(emulationParams({ width: 390, height: 844, scale: 0.8 }), {
    width: 390, height: 844, scale: 0.8, deviceScaleFactor: 0, mobile: false,
  })
})

test('scaleRect maps a page rect onto the scaled view', () => {
  assert.equal(scaleRect(undefined, 0.5), undefined)
  assert.deepEqual(scaleRect({ x: 800, y: 400, width: 200, height: 100 }, 0.5), { x: 400, y: 200, width: 100, height: 50 })
  assert.deepEqual(scaleRect({ x: 0, y: 0, width: 1, height: 1 }, 0.2), { x: 0, y: 0, width: 1, height: 1 })
})

test('agent clicks follow the scale of the shown size', async () => {
  for (const [device, x, y] of [[null, 900, 450], [{ width: 1280, height: 800, scale: 0.5 }, 450, 225]]) {
    const sent = []
    const dbg = { isAttached: () => true, sendCommand: async (method, params) => sent.push(params) }
    const tabs = { tabs: [{ view: { webContents: { debugger: dbg } } }], active: 0, device }
    await createAgentCommands(tabs).get('agentInput')({ kind: 'click', x: 900, y: 450 })
    assert.equal(sent.length, 3)
    for (const params of sent) assert.deepEqual([params.x, params.y], [x, y])
  }
})
