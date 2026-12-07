import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  buildRoleHint,
  clampTarget,
  nextTargetAfterRemove,
  orderForSend,
  sentOrderLabels,
} from './imageRoles.ts'

const imgs = ['a', 'b', 'c']

describe('orderForSend', () => {
  it('puts target first and preserves relative order of others', () => {
    assert.deepEqual(orderForSend(imgs, 0), ['a', 'b', 'c'])
    assert.deepEqual(orderForSend(imgs, 1), ['b', 'a', 'c'])
    assert.deepEqual(orderForSend(imgs, 2), ['c', 'a', 'b'])
    assert.deepEqual(orderForSend(imgs, 'none'), ['a', 'b', 'c'])
  })
})

describe('buildRoleHint', () => {
  it('omits hint for a single edit target', () => {
    assert.equal(buildRoleHint(1, 0), '')
  })
  it('describes multi-image edit vs references', () => {
    assert.match(buildRoleHint(2, 0), /Edit Image 1/)
    assert.match(buildRoleHint(2, 0), /Image 2/)
    assert.match(buildRoleHint(3, 1), /Image 2 and Image 3/)
  })
  it('describes reference-only mode', () => {
    assert.match(buildRoleHint(2, 'none'), /Draw a new image/)
    assert.match(buildRoleHint(3, 'none'), /Image 1, Image 2 and Image 3/)
    assert.match(buildRoleHint(1, 'none'), /a reference/)
  })
})

describe('nextTargetAfterRemove', () => {
  it('adjusts index when removing before target', () => {
    assert.equal(nextTargetAfterRemove(2, 0, 2), 1)
  })
  it('resets to 0 when removing the target', () => {
    assert.equal(nextTargetAfterRemove(1, 1, 2), 0)
  })
  it('keeps index when removing after target', () => {
    assert.equal(nextTargetAfterRemove(0, 2, 2), 0)
  })
  it('keeps none mode', () => {
    assert.equal(nextTargetAfterRemove('none', 0, 1), 'none')
  })
  it('returns 0 when list empty', () => {
    assert.equal(nextTargetAfterRemove(1, 0, 0), 0)
  })
})

describe('clampTarget', () => {
  it('clamps out of range indices', () => {
    assert.equal(clampTarget(5, 3), 2)
    assert.equal(clampTarget(-1, 3), 0)
  })
})

describe('sentOrderLabels', () => {
  it('marks first sent image as edit when target set', () => {
    const labels = sentOrderLabels(
      [{ base64: 'x', mime: 'image/png', name: 'one.png' }, { base64: 'y', mime: 'image/png', name: 'two.png' }],
      1,
    )
    assert.equal(labels[0].role, 'edit')
    assert.equal(labels[0].name, 'two.png')
    assert.equal(labels[1].role, 'reference')
  })
})