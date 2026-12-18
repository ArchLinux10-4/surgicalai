/** Boot / update marker files in the state dir. Pure fs — no electron. */
import fs from 'node:fs'
import path from 'node:path'

export const BOOT_OK = 'boot-ok'
export const BOOT_FAILED = 'boot-failed'
export const PENDING_UPDATE = 'pending-update.json'
export const ROLLED_BACK = 'update-rolled-back.json'
export const SKIPPED_VERSIONS = 'skipped-versions.json'
export const PREVIOUS_APP_DIR = 'previous-app'
export const LAST_VERSION = 'last-version'
/** Written by the first launch after an update once its window is on screen. */
export const APP_VISIBLE = 'update-app-visible.json'

function readJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return fallback
  }
}

function writeJson(file, data) {
  fs.writeFileSync(file, JSON.stringify(data), 'utf8')
}

export function recordBootOk(stateDir, version) {
  const dir = String(stateDir || '')
  if (!dir) return
  writeJson(path.join(dir, BOOT_OK), { version, at: new Date().toISOString() })
  fs.writeFileSync(path.join(dir, LAST_VERSION), String(version || '').trim(), 'utf8')
  try {
    fs.unlinkSync(path.join(dir, PENDING_UPDATE))
  } catch { /* */ }
  const prev = path.join(dir, PREVIOUS_APP_DIR)
  try {
    fs.rmSync(prev, { recursive: true, force: true })
  } catch { /* */ }
  try {
    fs.unlinkSync(path.join(dir, BOOT_FAILED))
  } catch { /* */ }
}

export function recordBootFailed(stateDir, version, message = '') {
  const dir = String(stateDir || '')
  if (!dir) return
  writeJson(path.join(dir, BOOT_FAILED), {
    version,
    message: String(message || '').slice(0, 2000),
    at: new Date().toISOString(),
  })
}

export function recordAppVisible(stateDir, version) {
  const dir = String(stateDir || '')
  if (!dir) return
  writeJson(path.join(dir, APP_VISIBLE), { version, at: new Date().toISOString() })
}

/** True once the app for `version` has put its window on screen. */
export function isAppVisible(stateDir, version) {
  const marker = readJson(path.join(String(stateDir || ''), APP_VISIBLE), null)
  return !!marker && String(marker.version || '') === String(version || '')
}

export function readBootOk(stateDir) {
  return readJson(path.join(stateDir, BOOT_OK), null)
}

export function readBootFailed(stateDir) {
  return readJson(path.join(stateDir, BOOT_FAILED), null)
}

export function clearBootMarkers(stateDir) {
  for (const name of [BOOT_OK, BOOT_FAILED, APP_VISIBLE]) {
    try {
      fs.unlinkSync(path.join(stateDir, name))
    } catch { /* */ }
  }
}

export function writePendingUpdate(stateDir, from, to) {
  writeJson(path.join(stateDir, PENDING_UPDATE), { from, to })
}

export function readRolledBack(stateDir) {
  return readJson(path.join(stateDir, ROLLED_BACK), null)
}

export function clearRolledBack(stateDir) {
  try {
    fs.unlinkSync(path.join(stateDir, ROLLED_BACK))
  } catch { /* */ }
}

export function writeRolledBack(stateDir, version, reason) {
  writeJson(path.join(stateDir, ROLLED_BACK), { version, reason })
}

export function readSkippedVersions(stateDir) {
  const data = readJson(path.join(stateDir, SKIPPED_VERSIONS), [])
  return Array.isArray(data) ? data.map(String) : []
}

export function addSkippedVersion(stateDir, version) {
  const v = String(version || '').trim()
  if (!v) return
  const list = readSkippedVersions(stateDir)
  if (!list.includes(v)) list.push(v)
  writeJson(path.join(stateDir, SKIPPED_VERSIONS), list)
}

export function removeSkippedVersion(stateDir, version) {
  const v = String(version || '').trim()
  const list = readSkippedVersions(stateDir).filter((item) => item !== v)
  writeJson(path.join(stateDir, SKIPPED_VERSIONS), list)
}