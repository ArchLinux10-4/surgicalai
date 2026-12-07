import assert from 'node:assert/strict'
import test from 'node:test'
import { viewKind, streamSocketOpen } from './browserView.ts'

test('external site defaults to stream', () => {
  const kind = viewKind({
    desktop: false,
    mode: 'stream',
    viewMode: 'preview',
    localHost: false,
    frameable: null,
    bridgeGaveUp: false,
  })
  assert.equal(kind, 'stream')
  assert.equal(streamSocketOpen(kind), true)
})

test('localhost blocked falls back to stream', () => {
  const kind = viewKind({
    desktop: false,
    mode: 'stream',
    viewMode: 'preview',
    localHost: true,
    frameable: false,
    bridgeGaveUp: false,
  })
  assert.equal(kind, 'stream')
})

test('desktop connecting and gave-up', () => {
  assert.equal(
    viewKind({
      desktop: true,
      mode: 'stream',
      viewMode: 'preview',
      localHost: false,
      frameable: null,
      bridgeGaveUp: false,
    }),
    'connecting',
  )
  assert.equal(
    viewKind({
      desktop: true,
      mode: 'stream',
      viewMode: 'preview',
      localHost: false,
      frameable: null,
      bridgeGaveUp: true,
    }),
    'stream',
  )
})

test('plain browser while native elsewhere', () => {
  assert.equal(
    viewKind({
      desktop: false,
      mode: 'native',
      viewMode: 'stream',
      localHost: false,
      frameable: null,
      bridgeGaveUp: false,
    }),
    'elsewhere',
  )
})