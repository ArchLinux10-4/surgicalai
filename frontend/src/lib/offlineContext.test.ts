import test from 'node:test'
import assert from 'node:assert/strict'

import { contextNeedsConfirm, contextOptions, contextPickerModel, shownContext } from './offlineContext.ts'

const muse = {
  id: 'muse-glimmer-1.5:30b-q4_K',
  label: 'Muse Glimmer 1.5 30B',
  aliases: ['muse-glimmer-1.5:latest'],
  max_ctx: 1048576,
  ctx_min: 32768,
  ctx_safe_max: 262144,
}
const qwen = { id: 'qwen3.8:27b', label: 'Qwen3.8 27B', max_ctx: 0 }

test('the picker follows the selected local model, including aliases', () => {
  const models = [qwen, muse]
  assert.equal(contextPickerModel(models, { architect_model: 'ollama:muse-glimmer-1.5:latest', ollama_model: qwen.id }), muse)
  assert.equal(contextPickerModel(models, { architect_model: 'claude-sonnet-5', ollama_model: muse.id }), muse)
  assert.equal(contextPickerModel(models, { architect_model: `ollama:${qwen.id}`, ollama_model: muse.id }), undefined)
  assert.equal(contextPickerModel(undefined, { architect_model: '', ollama_model: muse.id }), undefined)
})

test('an unset window shows the model default', () => {
  assert.equal(shownContext(0, muse), 32768)
  assert.equal(shownContext(131072, muse), 131072)
})

test('only a newly chosen window above the comfort cap needs confirmation', () => {
  assert.equal(contextNeedsConfirm(524288, 0, muse), true)
  assert.equal(contextNeedsConfirm(262144, 0, muse), false)
  // Already saved: saving an unrelated setting must not be blocked.
  assert.equal(contextNeedsConfirm(524288, 524288, muse), false)
  assert.equal(contextNeedsConfirm(524288, 0, undefined), false)
})

test('options run from the default to the model maximum', () => {
  assert.deepEqual(contextOptions(muse, 32768).map((o) => o.label), ['32K (default)', '64K', '128K', '256K', '512K', '1M'])
  assert.deepEqual(contextOptions(muse, 100000).map((o) => o.value).slice(1, 4), ['65536', '100000', '131072'])
})
