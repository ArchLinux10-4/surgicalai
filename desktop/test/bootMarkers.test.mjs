import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  BOOT_FAILED,
  BOOT_OK,
  LAST_VERSION,
  PENDING_UPDATE,
  PREVIOUS_APP_DIR,
  addSkippedVersion,
  readSkippedVersions,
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