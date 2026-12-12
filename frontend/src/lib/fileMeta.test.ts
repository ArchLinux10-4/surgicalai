import assert from 'node:assert/strict'
import test from 'node:test'
import { fileMetaLabel } from './fileMeta.ts'

test('fileMetaLabel omits empty rows and uses the singular', () => {
  assert.equal(fileMetaLabel(0, 0), '')
  assert.equal(fileMetaLabel(0, 4), '')
  assert.equal(fileMetaLabel(1, 0), '1 line')
  assert.equal(fileMetaLabel(80, 0), '80 lines')
  assert.equal(fileMetaLabel(77, 10), '77 lines · 10 symbols')
})
