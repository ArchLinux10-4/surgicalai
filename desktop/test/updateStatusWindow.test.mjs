import assert from 'node:assert/strict'
import test from 'node:test'
import {
  UPDATE_WINDOW,
  createUpdatePage,
  openUpdateStatusWindow,
  updateWindowOptions,
} from '../src/updateStatusWindow.mjs'

const flush = () => new Promise((resolve) => setImmediate(resolve))

function fakeWindowClass(calls) {
  const state = { finishLoading: null, closed: false, options: null }
  class Window {
    constructor(options) {
      state.options = options
      assert.equal(options.webPreferences.nodeIntegration, false)
      assert.equal(options.webPreferences.sandbox, true)
    }
    loadFile(path) {
      assert.match(path, /updateStatus\.html$/)
      calls.push('load')
      return new Promise((resolve) => { state.finishLoading = resolve })
    }
    isDestroyed() { return state.closed }
    close() { state.closed = true }
    getPosition() { return [120, 80] }
    webContents = { executeJavaScript: async (code) => { calls.push(code) } }
  }
  return { Window, state }
}

test('both windows use the same size so one can sit exactly on the other', () => {
  const inApp = updateWindowOptions({ closable: true })
  const helper = updateWindowOptions({ closable: false, position: { x: 120.4, y: 80.6 } })
  assert.equal(inApp.width, UPDATE_WINDOW.width)
  assert.equal(inApp.height, UPDATE_WINDOW.height)
  assert.equal(inApp.useContentSize, true)
  assert.deepEqual([helper.width, helper.height, helper.useContentSize], [inApp.width, inApp.height, true])
  assert.deepEqual([helper.x, helper.y], [120, 81])
  assert.equal(helper.closable, false)
  assert.equal(inApp.closable, true)
  assert.equal('x' in inApp, false)
  assert.equal('x' in updateWindowOptions({ position: { x: NaN, y: 1 } }), false)
})

test('a page that is still loading skips straight to the latest state', async () => {
  const calls = []
  const { Window, state } = fakeWindowClass(calls)
  const status = openUpdateStatusWindow(Window, { to: '0.1.116' })
  status.set('downloading', { percent: 5 })
  status.set('preparing', { percent: 40 })
  status.set('not-a-phase')
  assert.deepEqual(calls, ['load'])
  state.finishLoading()
  await flush()
  assert.equal(calls.length, 2) // load + one paint of the newest state
  assert.match(calls[1], /Preparing update/)
  assert.match(calls[1], /Updating to version 0\.1\.116/)
  status.set('closing')
  await flush()
  assert.equal(calls.length, 3)
  assert.match(calls[2], /Closing SurgicalAI/)
})

test('download progress reaches the page', async () => {
  const calls = []
  const { Window, state } = fakeWindowClass(calls)
  const status = openUpdateStatusWindow(Window)
  state.finishLoading()
  await flush()
  status.set('downloading', { percent: 43, received: 226_000_000, total: 524_000_000 })
  await flush()
  assert.match(calls.at(-1), /226 MB of 524 MB/)
  assert.match(calls.at(-1), /"percent":43/)
})

test('it reports its position so another window can be placed over it', () => {
  const { Window } = fakeWindowClass([])
  assert.deepEqual(openUpdateStatusWindow(Window).position(), { x: 120, y: 80 })
})

test('nothing is painted after the window is closed', async () => {
  const calls = []
  const { Window, state } = fakeWindowClass(calls)
  const status = openUpdateStatusWindow(Window)
  state.finishLoading()
  await flush()
  status.close()
  status.set('downloading')
  await flush()
  assert.equal(calls.length, 1)
})

test('a page that fails to load does not break the update', async () => {
  const warn = console.warn
  console.warn = () => {}
  try {
    class Window {
      constructor() {}
      loadFile() { return Promise.reject(new Error('no page')) }
      isDestroyed() { return false }
      close() {}
      webContents = { executeJavaScript: async () => { throw new Error('should not run') } }
    }
    const page = createUpdatePage(Window, {})
    page.render({ phase: 'closing' })
    assert.equal(await page.ready, false)
    await flush()
  } finally {
    console.warn = warn
  }
})
