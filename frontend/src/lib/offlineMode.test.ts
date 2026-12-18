import test from 'node:test'
import assert from 'node:assert/strict'
import { isOfflineSettings } from './offlineMode.ts'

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
