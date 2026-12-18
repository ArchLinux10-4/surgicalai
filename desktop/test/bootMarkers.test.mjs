import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  APP_VISIBLE,
  BOOT_FAILED,
  BOOT_OK,
  LAST_VERSION,
  PENDING_UPDATE,
  PREVIOUS_APP_DIR,
  addSkippedVersion,
  clearBootMarkers,
  isAppVisible,
  readSkippedVersions,
  recordAppVisible,
  recordBootFailed,
  recordBootOk,
} from '../src/bootMarkers.mjs'

test('recordBootOk writes last-version and clears pending state', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-boot-'))
  fs.writeFileSync(path.join(dir, PENDING_UPDATE), '{}')
  fs.mkdirSync(path.join(dir, PREVIOUS_APP_DIR), { recursive: true })
  recordBootOk(dir, '0.1.21')
  assert.equal(fs.readFileSync(path.join(dir, LAST_VERSION), 'utf8'), '0.1.21')
  assert.ok(fs.existsSync(path.join(dir, BOOT_OK)))
  assert.throws(() => fs.readFileSync(path.join(dir, PENDING_UPDATE)))
  assert.throws(() => fs.statSync(path.join(dir, PREVIOUS_APP_DIR)))
})

test('recordBootFailed writes marker', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-boot-'))
  recordBootFailed(dir, '0.1.22', 'boom')
  const data = JSON.parse(fs.readFileSync(path.join(dir, BOOT_FAILED), 'utf8'))
  assert.equal(data.version, '0.1.22')
  assert.equal(data.message, 'boom')
})

test('skipped versions round trip', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-boot-'))
  addSkippedVersion(dir, '0.1.20')
  addSkippedVersion(dir, '0.1.20')
  assert.deepEqual(readSkippedVersions(dir), ['0.1.20'])
})
test('the new app announces its window, and only for its own version', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-boot-'))
  assert.equal(isAppVisible(dir, '0.1.116'), false)
  recordAppVisible(dir, '0.1.116')
  assert.ok(fs.existsSync(path.join(dir, APP_VISIBLE)))
  assert.equal(isAppVisible(dir, '0.1.116'), true)
  assert.equal(isAppVisible(dir, '0.1.117'), false) // a stale marker from another update does not count
  assert.equal(isAppVisible(dir, ''), false)
  assert.equal(isAppVisible('', '0.1.116'), false)
  fs.rmSync(dir, { recursive: true, force: true })
})

test('clearing boot markers also clears the window marker', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-boot-'))
  recordAppVisible(dir, '0.1.116')
  fs.writeFileSync(path.join(dir, BOOT_OK), '{}')
  fs.writeFileSync(path.join(dir, BOOT_FAILED), '{}')
  clearBootMarkers(dir)
  assert.deepEqual(fs.readdirSync(dir), [])
  fs.rmSync(dir, { recursive: true, force: true })
})
