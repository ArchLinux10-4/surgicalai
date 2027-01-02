import test from 'node:test'
import assert from 'node:assert/strict'
import { allowCloudRun, degradeModeForOffline, isLargeLocalModel, isOfflineSettings } from './offlineMode.ts'

test('missing settings are online', () => {
  assert.equal(isOfflineSettings(null), false)
  assert.equal(isOfflineSettings(undefined), false)
  assert.equal(isOfflineSettings({}), false)
})

test('a cloud model with no offline switch stays online', () => {
  assert.equal(isOfflineSettings({
    architect_model: 'gpt-4.1',
    ollama_enabled: false,
    openai_api_key_set: true,
  }), false)
  assert.equal(isOfflineSettings({
    architect_model: 'claude-sonnet-5',
    ollama_enabled: false,
    openai_api_key_set: false,
  }), false)
})

test('ollama_enabled is offline even when an OpenAI key is saved', () => {
  assert.equal(isOfflineSettings({
    architect_model: 'gpt-4.1',
    ollama_enabled: true,
    openai_api_key_set: true,
  }), true)
  assert.equal(isOfflineSettings({
    ollama_enabled: true,
    openai_api_key_set: false,
  }), true)
})

test('an ollama: model is offline even when the switch is off', () => {
  assert.equal(isOfflineSettings({
    architect_model: 'ollama:qwen2.5-coder:7b',
    ollama_enabled: false,
    openai_api_key_set: true,
  }), true)
})

function withDialogs(answer: boolean, run: () => void) {
  const seen: string[] = []
  ;(globalThis as any).window = {
    confirm: (text: string) => { seen.push(`confirm ${text}`); return answer },
    alert: (text: string) => { seen.push(`alert ${text}`) },
  }
  try { run() } finally { delete (globalThis as any).window }
  return seen
}

test('allowCloudRun does not ask when online', () => {
  const seen = withDialogs(false, () => {
    for (const action of ['Build', 'Resume', 'Resume run'] as const) {
      assert.equal(allowCloudRun({ architect_model: 'claude-sonnet-5' }, action), true)
    }
  })
  assert.deepEqual(seen, [])
})

test('allowCloudRun asks when offline and returns the answer', () => {
  for (const answer of [true, false]) {
    const seen = withDialogs(answer, () => {
      assert.equal(allowCloudRun({ ollama_enabled: true }, 'Build'), answer)
    })
    assert.equal(seen.length, 1)
    assert.match(seen[0], /^confirm .*this plan/)
  }
})

test('an Agent-run Resume with a local model picked sends nothing and does not ask', () => {
  const seen = withDialogs(true, () => {
    assert.equal(allowCloudRun({ architect_model: 'ollama:qwen3.8:27b' }, 'Resume run'), false)
  })
  assert.equal(seen.length, 1)
  assert.match(seen[0], /^alert /)
})

const LOCAL = [
  { id: 'ollama:qwen3.8:27b', tools: true },
  { id: 'ollama:qwen2.5-coder:7b', tools: false },
  { id: 'claude-sonnet-5' },
]

test('only a large local model can plan', () => {
  assert.equal(isLargeLocalModel({ architect_model: 'ollama:qwen3.8:27b' }, LOCAL), true)
  assert.equal(isLargeLocalModel({ architect_model: 'ollama:qwen2.5-coder:7b' }, LOCAL), false)
  assert.equal(isLargeLocalModel({ ollama_enabled: true, ollama_model: 'qwen3.8:27b' }, LOCAL), true)
  // The switch with a cloud model picked runs the saved local model, 7B by default.
  assert.equal(isLargeLocalModel({ ollama_enabled: true, architect_model: 'claude-sonnet-5' }, LOCAL), false)
  assert.equal(isLargeLocalModel({ architect_model: 'claude-sonnet-5' }, LOCAL), false)
  assert.equal(isLargeLocalModel({ architect_model: 'ollama:qwen3.8:27b' }, []), false)
})

test('offline keeps Plan only for a large model and never keeps Agent', () => {
  assert.equal(degradeModeForOffline('plan', true, true), 'plan')
  assert.equal(degradeModeForOffline('plan', true, false), 'ask')
  assert.equal(degradeModeForOffline('agent', true, true), 'edit')
  assert.equal(degradeModeForOffline('plan', false), 'plan')
  assert.equal(degradeModeForOffline('agent', false), 'agent')
})
