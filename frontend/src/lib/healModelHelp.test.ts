/**
 * Run from frontend/: node --experimental-strip-types --test src/lib/healModelHelp.test.ts
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { FAILBACK_ROLE, HEAL_MODEL_ROWS } from './healModelHelp.ts'

const roles: Record<string, string> = JSON.parse(
  fs.readFileSync(new URL('../../../backend/data/model_roles.json', import.meta.url), 'utf8'),
).roles

describe('heal model help matches backend/data/model_roles.json', () => {
  for (const row of HEAL_MODEL_ROWS) {
    it(`${row.role} runs ${row.model}`, () => {
      assert.equal(roles[row.role], row.model)
    })
  }

  it('the failback model is the one in the file', () => {
    const withThen = HEAL_MODEL_ROWS.filter((r) => r.then)
    assert.equal(withThen.length, 1)
    assert.equal(roles[FAILBACK_ROLE], withThen[0].then)
  })

  it('has no repeated role', () => {
    const seen = HEAL_MODEL_ROWS.map((r) => r.role)
    assert.equal(new Set(seen).size, seen.length)
  })
})
