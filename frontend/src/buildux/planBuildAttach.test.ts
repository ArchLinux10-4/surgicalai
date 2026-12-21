// The pause decision used by lib/planBuildAttach.ts and buildux/buildReducer.ts
// lives in lib/buildPause.ts. This test imports that production module.
// (lib/planBuildAttach.ts itself cannot load under node: it imports the API
// client and store.)
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { buildPauseNotice } from '../lib/buildPause.ts'

describe('build_paused handling', () => {
  it('shows the credit message only for credit pauses', () => {
    assert.equal(buildPauseNotice({ reason: 'credits' }).toastTitle, 'Credits ran out')
    assert.notEqual(buildPauseNotice({ reason: 'question' }).toastTitle, 'Credits ran out')
  })
})
