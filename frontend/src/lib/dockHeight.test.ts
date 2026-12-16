import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DOCK_DEFAULT, DOCK_HEIGHT_KEY, DOCK_MIN,
  clampDockHeight, clearDockHeight, dockMax, heightForKey, parseDockHeight, readDockHeight, writeDockHeight,
} from './dockHeight.ts'

function memory() {
  const data = new Map<string, string>()
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => { data.set(k, v) },
    removeItem: (k: string) => { data.delete(k) },
  }
}

test('height stays between the minimum and most of the window', () => {
  assert.equal(clampDockHeight(10, 900), DOCK_MIN)
  assert.equal(clampDockHeight(5000, 900), dockMax(900))
  assert.equal(dockMax(900), 540)
  assert.equal(clampDockHeight(300, 900), 300)
})

test('phones get a smaller ceiling', () => {
  assert.equal(dockMax(800, true), 320)
  assert.ok(dockMax(800, true) < dockMax(800, false))
})

test('a tiny window never drops the ceiling below the minimum', () => {
  assert.equal(dockMax(100), DOCK_MIN)
})

test('garbage heights fall back to the default', () => {
  assert.equal(clampDockHeight(Number.NaN, 900), DOCK_DEFAULT)
})

test('saved heights are validated', () => {
  assert.equal(parseDockHeight('240'), 240)
  assert.equal(parseDockHeight(null), null)
  assert.equal(parseDockHeight(''), null)
  assert.equal(parseDockHeight('abc'), null)
  assert.equal(parseDockHeight('12'), null)
  assert.equal(parseDockHeight('99999'), null)
})

test('height round-trips through storage and tolerates a broken store', () => {
  const store = memory()
  assert.equal(readDockHeight(store), null)
  writeDockHeight(311.6, store)
  assert.equal(store.getItem(DOCK_HEIGHT_KEY), '312')
  assert.equal(readDockHeight(store), 312)
  const broken = {
    getItem: () => { throw new Error('denied') },
    setItem: () => { throw new Error('denied') },
    removeItem: () => { throw new Error('denied') },
  }
  assert.equal(readDockHeight(broken), null)
  assert.doesNotThrow(() => writeDockHeight(300, broken))
  assert.doesNotThrow(() => clearDockHeight(broken))
  clearDockHeight(store)
  assert.equal(readDockHeight(store), null)
})

test('keyboard follows the splitter pattern: up grows, down shrinks', () => {
  assert.equal(heightForKey('ArrowUp', 200, 900), 216)
  assert.equal(heightForKey('ArrowDown', 200, 900), 184)
  assert.equal(heightForKey('PageUp', 200, 900), 264)
  assert.equal(heightForKey('PageDown', 200, 900), 136)
  assert.equal(heightForKey('Home', 200, 900), DOCK_MIN)
  assert.equal(heightForKey('End', 200, 900), dockMax(900))
  assert.equal(heightForKey('Enter', 400, 900), DOCK_DEFAULT)
})

test('keyboard never leaves the allowed range and ignores other keys', () => {
  assert.equal(heightForKey('ArrowDown', DOCK_MIN, 900), DOCK_MIN)
  assert.equal(heightForKey('ArrowUp', dockMax(900), 900), dockMax(900))
  assert.equal(heightForKey('a', 200, 900), null)
  assert.equal(heightForKey('Tab', 200, 900), null)
})
