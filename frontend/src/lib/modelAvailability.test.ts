import test from 'node:test'
import assert from 'node:assert/strict'
import { missingModelNote } from './modelAvailability.ts'

const CATALOG = ['claude-sonnet-5', 'gpt-6-luna']

test('empty catalog returns no note', () => {
  assert.equal(missingModelNote('gpt-4.1', [], false), '')
})

test('a listed id returns no note', () => {
  assert.equal(missingModelNote('claude-sonnet-5', CATALOG, false), '')
})

test('an ollama id returns no note', () => {
  assert.equal(missingModelNote('ollama:qwen2.5-coder:7b', CATALOG, false), '')
})

test('a GPT id without a key needs an OpenAI key', () => {
  assert.equal(missingModelNote('gpt-4.1', CATALOG, false), 'needs OpenAI key')
})

test('a GPT id with a key is just not available', () => {
  assert.equal(missingModelNote('gpt-4.1', CATALOG, true), 'not available')
})
