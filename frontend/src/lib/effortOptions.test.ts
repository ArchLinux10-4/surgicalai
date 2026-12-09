import test from 'node:test'
import assert from 'node:assert/strict'
import { effortOptions } from './effortOptions.ts'

test('no levels means no control', () => {
  assert.deepEqual(effortOptions(undefined), [])
  assert.deepEqual(effortOptions({ effort_levels: [] }), [])
})

test('default label names the app default', () => {
  const options = effortOptions({ effort_levels: ['low', 'medium', 'high'], effort_default: 'medium' })
  assert.equal(options[0].value, '')
  assert.equal(options[0].label, 'Default (Medium)')
  assert.deepEqual(options.slice(1).map((o) => o.value), ['low', 'medium', 'high'])
})

test('a model with no app default says vendor', () => {
  const options = effortOptions({ effort_levels: ['low', 'high'], effort_default: null })
  assert.equal(options[0].label, 'Default (vendor)')
})
