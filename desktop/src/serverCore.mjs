import fs from 'node:fs'
import path from 'node:path'
import { compareVersions } from './pure.mjs'

function resolvePort() {
  if (process.env.SURGICALAI_SMOKE === '1') {
    const parsed = Number(process.env.SURGICALAI_PORT)
    if (Number.isInteger(parsed) && parsed > 0 && parsed < 65536) return parsed
  }
  return 47321
}

export const PORT = resolvePort()

export function buildBackendEnv(base, { stateDir, bridgeTokenFile, ollamaApp, ripgrep }) {
  const env = { ...base }
  delete env.DATABASE_URL
  delete env.JWT_SECRET
  env.SURGICALAI_STATE_DIR = stateDir
  env.SURGICALAI_BRIDGE_TOKEN_FILE = bridgeTokenFile
  if (ollamaApp) env.SURGICALAI_OLLAMA_APP = ollamaApp
  if (ripgrep) env.SURGICALAI_RIPGREP = ripgrep
  if (!env.SURGICALAI_PICKER_URL) {
    env.SURGICALAI_PICKER_URL = 'http://127.0.0.1:18765'
  }
  env.PYTHONDONTWRITEBYTECODE = '1'
  env.PYTHONNOUSERSITE = '1'
  const extra = '/opt/homebrew/bin:/usr/local/bin'
  const sep = path.delimiter
  env.PATH = env.PATH ? `${env.PATH}${sep}${extra}` : extra
  return env
}

export function backendCommand(resourcesPath) {
  const python = path.join(resourcesPath, 'python', 'bin', 'python3')
  return {
    cmd: python,
    args: ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(PORT)],
    cwd: path.join(resourcesPath, 'backend'),
  }
}

export function isOurServer(commandLine) {
  const line = String(commandLine || '')
  return line.includes('Contents/Resources/python/bin/python3')
    && line.includes('uvicorn')
    && line.includes('main:app')
    && line.includes(`--port ${PORT}`)
}

export function versionDecision({ current, last, dbExists, snapshotExists }) {
  const lastTrim = String(last || '').trim()
  if (lastTrim && compareVersions(current, lastTrim) < 0) return 'downgrade'
  if (dbExists && !snapshotExists) {
    if (!lastTrim || compareVersions(current, lastTrim) > 0) return 'snapshot'
  }
  return 'none'
}

/**
 * True when this launch is the first one after an update. The app window then
 * drops its saved web pages once, so it cannot show the previous version's
 * screen from its cache. A first-ever launch has nothing cached.
 */
export function shouldClearWebCache({ current, last }) {
  const lastTrim = String(last || '').trim()
  return Boolean(lastTrim) && lastTrim !== String(current || '').trim()
}

export function snapshotDb(stateDir, version, fsImpl = fs) {
  const destDir = path.join(stateDir, 'backups', `pre-${version}`)
  if (fsImpl.existsSync(destDir)) return { ok: true, skipped: true }
  const db = path.join(stateDir, 'surgicalai.db')
  if (!fsImpl.existsSync(db)) return { ok: true, skipped: true, reason: 'no-db' }
  fsImpl.mkdirSync(destDir, { recursive: true })
  for (const name of ['surgicalai.db', 'surgicalai.db-wal', 'surgicalai.db-shm']) {
    const src = path.join(stateDir, name)
    if (fsImpl.existsSync(src)) {
      fsImpl.copyFileSync(src, path.join(destDir, name))
    }
  }
  return { ok: true, skipped: false }
}

export function pruneBackups(stateDir, keep = 5, fsImpl = fs) {
  const root = path.join(stateDir, 'backups')
  if (!fsImpl.existsSync(root)) return
  const entries = fsImpl.readdirSync(root, { withFileTypes: true })
    .filter((d) => d.isDirectory() && d.name.startsWith('pre-'))
    .map((d) => {
      const full = path.join(root, d.name)
      return { full, mtime: fsImpl.statSync(full).mtimeMs }
    })
    .sort((a, b) => b.mtime - a.mtime)
  for (const entry of entries.slice(keep)) {
    fsImpl.rmSync(entry.full, { recursive: true, force: true })
  }
}
/** Written by the backend while offline mode is on. The timed update check waits. */
export const OFFLINE_FLAG = 'offline-mode'

/** A broken backend cannot turn offline mode off, so updates are checked as usual. */
export function skipTimedUpdateCheck(stateDir, backendFailed, fsImpl = fs) {
  return !backendFailed && !!stateDir && fsImpl.existsSync(path.join(stateDir, OFFLINE_FLAG))
}

/** pkill pattern for Ollama processes started from inside this app. */
export function bundledOllamaPattern(resourcesPath) {
  const prefix = path.join(resourcesPath, 'Ollama.app') + '/'
  return `^${prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`
}
