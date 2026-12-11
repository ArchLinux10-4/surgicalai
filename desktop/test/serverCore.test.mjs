import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  PORT,
  backendCommand,
  buildBackendEnv,
  isOurServer,
  pruneBackups,
  shouldClearWebCache,
  snapshotDb,
  versionDecision,
} from '../src/serverCore.mjs'

test('buildBackendEnv strips hosted secrets and sets state', () => {
  const env = buildBackendEnv({
    DATABASE_URL: 'postgres://x',
    JWT_SECRET: 's',
    PATH: '/usr/bin',
  }, { stateDir: '/data', bridgeTokenFile: '/data/tok' })
  assert.equal(env.DATABASE_URL, undefined)
  assert.equal(env.JWT_SECRET, undefined)
  assert.equal(env.SURGICALAI_STATE_DIR, '/data')
  assert.equal(env.SURGICALAI_BRIDGE_TOKEN_FILE, '/data/tok')
  assert.equal(env.SURGICALAI_OLLAMA_APP, undefined)
  assert.equal(env.SURGICALAI_PICKER_URL, 'http://127.0.0.1:18765')
  assert.match(env.PATH, /homebrew/)
  const withApp = buildBackendEnv({}, { stateDir: '/d', bridgeTokenFile: '/t', ollamaApp: '/Apps/Ollama.app' })
  assert.equal(withApp.SURGICALAI_OLLAMA_APP, '/Apps/Ollama.app')
})

test('buildBackendEnv passes the bundled ripgrep only when present', () => {
  const none = buildBackendEnv({}, { stateDir: '/d', bridgeTokenFile: '/t', ripgrep: '' })
  assert.equal(none.SURGICALAI_RIPGREP, undefined)
  const some = buildBackendEnv({}, { stateDir: '/d', bridgeTokenFile: '/t', ripgrep: '/R/bin/rg' })
  assert.equal(some.SURGICALAI_RIPGREP, '/R/bin/rg')
})

test('backendCommand points at resources layout', () => {
  const { cmd, args, cwd } = backendCommand('/Applications/SurgicalAI.app/Contents/Resources')
  assert.match(cmd, /python\/bin\/python3$/)
  assert.deepEqual(args, ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(PORT)])
  assert.match(cwd, /backend$/)
})

test('isOurServer', () => {
  const line = '/Applications/SurgicalAI.app/Contents/Resources/python/bin/python3 -m uvicorn main:app --host 127.0.0.1 --port 47321'
  assert.equal(isOurServer(line), true)
  assert.equal(isOurServer('python -m uvicorn main:app'), false)
})

test('versionDecision branches', () => {
  assert.equal(versionDecision({ current: '0.2.0', last: '0.3.0', dbExists: true, snapshotExists: false }), 'downgrade')
  assert.equal(versionDecision({ current: '0.3.0', last: '0.2.0', dbExists: true, snapshotExists: false }), 'snapshot')
  assert.equal(versionDecision({ current: '0.3.0', last: '0.3.0', dbExists: true, snapshotExists: false }), 'none')
  assert.equal(versionDecision({ current: '0.1.0', last: '', dbExists: true, snapshotExists: false }), 'snapshot')
  assert.equal(versionDecision({ current: '0.2.0', last: '0.1.0', dbExists: true, snapshotExists: true }), 'none')
})

test('shouldClearWebCache only on the first launch after an update', () => {
  assert.equal(shouldClearWebCache({ current: '0.1.9', last: '0.1.8' }), true)
  assert.equal(shouldClearWebCache({ current: '0.1.9', last: '0.1.9' }), false)
  assert.equal(shouldClearWebCache({ current: '0.1.9', last: '' }), false)
  assert.equal(shouldClearWebCache({ current: '0.1.9', last: ' 0.1.8\n' }), true)
})

test('snapshotDb copies once and prune keeps five', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-snap-'))
  const stateDir = path.join(root, 'state')
  fs.mkdirSync(stateDir)
  fs.writeFileSync(path.join(stateDir, 'surgicalai.db'), 'db')
  fs.writeFileSync(path.join(stateDir, 'surgicalai.db-wal'), 'wal')
  snapshotDb(stateDir, '1.0.0')
  const dest = path.join(stateDir, 'backups', 'pre-1.0.0', 'surgicalai.db')
  assert.equal(fs.readFileSync(dest, 'utf8'), 'db')
  const before = fs.statSync(dest).mtimeMs
  snapshotDb(stateDir, '1.0.0')
  assert.equal(fs.statSync(dest).mtimeMs, before)

  const backups = path.join(stateDir, 'backups')
  for (let i = 0; i < 7; i++) {
    const d = path.join(backups, `pre-0.${i}.0`)
    fs.mkdirSync(d)
    fs.writeFileSync(path.join(d, 'marker'), String(i))
  }
  fs.writeFileSync(path.join(backups, 'keep-me.txt'), 'x')
  pruneBackups(stateDir, 5)
  const left = fs.readdirSync(backups).filter((n) => n.startsWith('pre-')).length
  assert.equal(left, 5)
  assert.ok(fs.existsSync(path.join(backups, 'keep-me.txt')))
  assert.ok(fs.existsSync(path.join(stateDir, 'surgicalai.db')))
  fs.rmSync(root, { recursive: true, force: true })
})