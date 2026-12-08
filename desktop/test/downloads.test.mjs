import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { installDownloadPolicy, shouldAllowDownload } from '../src/downloads.mjs'

test('shouldAllowDownload accepts only matching integer ids', () => {
  assert.equal(shouldAllowDownload(1, 1), true)
  assert.equal(shouldAllowDownload(1, 2), false)
  assert.equal(shouldAllowDownload(undefined, 1), false)
  assert.equal(shouldAllowDownload(1, undefined), false)
})

function makeItem() {
  const item = new EventEmitter()
  let cancelled = 0
  item.cancel = () => {
    cancelled += 1
  }
  item.getFilename = () => 'file.txt'
  return { item, cancelled: () => cancelled }
}

function triggerDownload(sess, item, sourceWebContents) {
  sess.emit('will-download', {}, item, sourceWebContents)
}

test('app-window download is not cancelled', () => {
  const sess = new EventEmitter()
  sess.listenerCount = (ev) => sess.listeners(ev).length
  const appId = 42
  const { item, cancelled } = makeItem()
  installDownloadPolicy(sess, () => ({ id: appId }), { dialog: { showErrorBox: () => {} } })
  triggerDownload(sess, item, { id: appId })
  assert.equal(cancelled(), 0)
})

test('browser tab download is cancelled', () => {
  const sess = new EventEmitter()
  const { item, cancelled } = makeItem()
  installDownloadPolicy(sess, () => ({ id: 1 }), { dialog: { showErrorBox: () => {} } })
  triggerDownload(sess, item, { id: 99 })
  assert.equal(cancelled(), 1)
})

test('missing source webContents is cancelled', () => {
  const sess = new EventEmitter()
  const { item, cancelled } = makeItem()
  installDownloadPolicy(sess, () => ({ id: 1 }), { dialog: { showErrorBox: () => {} } })
  triggerDownload(sess, item, undefined)
  assert.equal(cancelled(), 1)
})

test('interrupted app download shows error box', () => {
  const sess = new EventEmitter()
  let boxCalls = 0
  const dialog = {
    showErrorBox: () => {
      boxCalls += 1
    },
  }
  const appId = 7
  const { item } = makeItem()
  installDownloadPolicy(sess, () => ({ id: appId }), { dialog })
  triggerDownload(sess, item, { id: appId })
  item.emit('done', {}, 'interrupted')
  assert.equal(boxCalls, 1)
})

test('cancelled app download does not show error box', () => {
  const sess = new EventEmitter()
  let boxCalls = 0
  const dialog = { showErrorBox: () => { boxCalls += 1 } }
  const { item } = makeItem()
  installDownloadPolicy(sess, () => ({ id: 1 }), { dialog })
  triggerDownload(sess, item, { id: 1 })
  item.emit('done', {}, 'cancelled')
  assert.equal(boxCalls, 0)
})

test('completed app download does not show error box', () => {
  const sess = new EventEmitter()
  let boxCalls = 0
  const dialog = { showErrorBox: () => { boxCalls += 1 } }
  const { item } = makeItem()
  installDownloadPolicy(sess, () => ({ id: 1 }), { dialog })
  triggerDownload(sess, item, { id: 1 })
  item.emit('done', {}, 'completed')
  assert.equal(boxCalls, 0)
})

test('installDownloadPolicy registers only one listener per session', () => {
  const sess = new EventEmitter()
  sess.listenerCount = (ev) => sess.listeners(ev).length
  const deps = { dialog: { showErrorBox: () => {} } }
  installDownloadPolicy(sess, () => ({ id: 1 }), deps)
  installDownloadPolicy(sess, () => ({ id: 1 }), deps)
  assert.equal(sess.listenerCount('will-download'), 1)
})