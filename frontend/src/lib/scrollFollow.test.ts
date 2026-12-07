import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { nextPinned, shouldShowJump } from './scrollFollow.ts'

describe('nextPinned', () => {
  it('growth keeps pin', () => {
    assert.equal(
      nextPinned({ pinned: true, prevTop: 500, scrollTop: 500, scrollHeight: 1500, clientHeight: 400 }),
      true,
    )
  })

  it('upward scroll un-pins', () => {
    assert.equal(
      nextPinned({ pinned: true, prevTop: 500, scrollTop: 480, scrollHeight: 1000, clientHeight: 400 }),
      false,
    )
  })

  it('growth while un-pinned stays un-pinned', () => {
    assert.equal(
      nextPinned({ pinned: false, prevTop: 300, scrollTop: 300, scrollHeight: 1500, clientHeight: 400 }),
      false,
    )
  })

  it('downward move into band re-pins', () => {
    assert.equal(
      nextPinned({ pinned: false, prevTop: 540, scrollTop: 560, scrollHeight: 1000, clientHeight: 400 }),
      true,
    )
  })

  it('content shrink at bottom stays pinned', () => {
    assert.equal(
      nextPinned({ pinned: true, prevTop: 600, scrollTop: 560, scrollHeight: 960, clientHeight: 400 }),
      true,
    )
  })
})

describe('shouldShowJump', () => {
  it('shows when far and un-pinned', () => {
    assert.equal(shouldShowJump(false, 500), true)
  })

  it('hides when pinned', () => {
    assert.equal(shouldShowJump(true, 500), false)
  })

  it('hides when close to bottom', () => {
    assert.equal(shouldShowJump(false, 50), false)
  })
})