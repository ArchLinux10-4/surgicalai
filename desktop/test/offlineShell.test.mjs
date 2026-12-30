import test from 'node:test'
import assert from 'node:assert/strict'
import { bundledOllamaPattern, skipTimedUpdateCheck } from '../src/serverCore.mjs'
import { createUpdateScheduler } from '../src/updateScheduler.mjs'

const has = (yes) => ({ existsSync: () => yes })

test('timed update check is skipped only while the offline flag is there', () => {
  assert.equal(skipTimedUpdateCheck('/s', false, has(true)), true)
  assert.equal(skipTimedUpdateCheck('/s', false, has(false)), false)
  assert.equal(skipTimedUpdateCheck('/s', true, has(true)), false)
})

test('the scheduler does not call check while skipped', async () => {
  let offline = true
  let calls = 0
  const s = createUpdateScheduler({ check: async () => { calls++ }, skip: () => offline })
  await s.runNow()
  assert.equal(calls, 0)
  offline = false
  await s.runNow()
  assert.equal(calls, 1)
})

test('the Ollama pattern matches only processes inside this app', () => {
  const re = new RegExp(bundledOllamaPattern('/Applications/SurgicalAI.app/Contents/Resources'))
  assert.ok(re.test('/Applications/SurgicalAI.app/Contents/Resources/Ollama.app/Contents/Resources/ollama serve'))
  assert.ok(!re.test('/Applications/Ollama.app/Contents/Resources/ollama serve'))
  assert.ok(!re.test('/Applications/SurgicalAIxapp/Contents/Resources/Ollama.app/x'))
})
