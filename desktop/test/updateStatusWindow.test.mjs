import assert from 'node:assert/strict'
import test from 'node:test'
import { openUpdateStatusWindow } from '../src/updateStatusWindow.mjs'

const flush = () => new Promise((resolve) => setImmediate(resolve))

test('update status loads once and queues both stages in the same window', async () => {
  const calls = []
  let finishLoading
  let closed = false
  class Window {
    constructor(options) {
      assert.equal(options.webPreferences.nodeIntegration, false)
    }
    loadFile(path) {
      assert.match(path, /updateStatus\.html$/)
      calls.push('load')
      return new Promise((resolve) => { finishLoading = resolve })
    }
    isDestroyed() { return closed }
    close() { closed = true }
    webContents = { executeJavaScript: async (code) => calls.push(code) }
  }
  const status = openUpdateStatusWindow(Window)
  status.set('downloading')
  status.set('installing')
  status.set('unknown')
  assert.deepEqual(calls, ['load'])
  finishLoading()
  await flush()
  assert.equal(calls.length, 3)
  assert.match(calls[1], /Downloading update/)
  assert.match(calls[2], /Installing update/)
  status.close()
  status.set('downloading')
  await flush()
  assert.equal(calls.length, 3)
})
