import test from 'node:test'
import assert from 'node:assert/strict'
import { parsePlanLink, planLinkHref } from './planLink.ts'

const ID = '11111111-2222-4333-8444-555555555555'

test('round trips a plan id through a hash link', () => {
  assert.equal(parsePlanLink(planLinkHref(ID)), ID)
})

test('rejects anything that is not a plan hash', () => {
  assert.equal(parsePlanLink(''), null)
  assert.equal(parsePlanLink('https://example.com/#plan/' + ID), null)
  assert.equal(parsePlanLink('#plan/not-a-uuid'), null)
  assert.equal(parsePlanLink('#plan/' + ID + '/extra'), null)
  assert.equal(parsePlanLink('plan://' + ID), null)
})
