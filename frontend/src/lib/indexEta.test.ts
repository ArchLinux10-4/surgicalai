/**
 * Run from frontend/: node --experimental-strip-types --test src/lib/indexEta.test.ts
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { etaMinutes, etaText, pushSample } from './indexEta.ts'

describe('etaMinutes', () => {
  it('says nothing until there are two samples at least 15 seconds apart', () => {
    assert.equal(etaMinutes([], 100), null)
    assert.equal(etaMinutes([{ t: 0, done: 0 }], 100), null)
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 14_000, done: 50 }], 100), null)
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 15_000, done: 50 }], 100) !== null, true)
  })

  it('divides what is left by the observed speed', () => {
    // 60 files in 60 s is 1 file/s: 600 left is 600 s, 10 minutes.
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 60 }], 600), 10)
    // a Mac half as fast takes twice as long for the same folder
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 30 }], 600), 20)
    // a faster one, 4x
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 240 }], 600), 3)
  })

  it('rounds up and never reports less than a minute', () => {
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 60 }], 61), 2)
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 60 }], 5), 1)
  })

  it('has no estimate when nothing is left or nothing progressed', () => {
    assert.equal(etaMinutes([{ t: 0, done: 5 }, { t: 60_000, done: 5 }], 100), null)
    assert.equal(etaMinutes([{ t: 0, done: 0 }, { t: 60_000, done: 60 }], 0), null)
  })
})

describe('pushSample', () => {
  it('keeps only the last 90 seconds', () => {
    let s = pushSample([], 0, 0)
    s = pushSample(s, 50_000, 10)
    s = pushSample(s, 100_000, 20)
    assert.deepEqual(s.map((x) => x.t), [50_000, 100_000])
  })

  it('starts over when progress goes backwards, as in a re-index', () => {
    let s = pushSample([], 0, 0)
    s = pushSample(s, 20_000, 80)
    s = pushSample(s, 40_000, 3)
    assert.deepEqual(s, [{ t: 40_000, done: 3 }])
  })
})

describe('etaText', () => {
  it('words the estimate', () => {
    assert.equal(etaText(null), '')
    assert.equal(etaText(1), 'about a minute left')
    assert.equal(etaText(12), 'about 12 minutes left')
    assert.equal(etaText(180), 'about 3 hours left')
  })
})
