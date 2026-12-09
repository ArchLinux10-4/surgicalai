import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  HELPER_PORT,
  buildHelperEnv,
  ensureToken,
  helperCommand,
  helperPaths,
  startHelper,
} from '../src/helper.mjs'

test('helperCommand uses bundled python and the bundled script', () => {
  const { cmd, args, cwd } = helperCommand('/Applications/SurgicalAI.app/Contents/Resources')
  assert.match(cmd, /python\/bin\/python3$/)
  assert.match(args[0], /helper\/macos-folder-helper\.py$/)
  assert.match(cwd, /helper$/)
})

test('helperPaths match where the backend looks for tokens', () => {
  const p = helperPaths('/Users/x')
  assert.equal(p.pickerToken, '/Users/x/.surgicalai/folder-helper-token')
  assert.equal(p.localToken, '/Users/x/.surgicalai/local-agent-token')
})

test('buildHelperEnv sets port and token files and drops hosted secrets', () => {
  const env = buildHelperEnv({ DATABASE_URL: 'x', JWT_SECRET: 'y', PATH: '/usr/bin' }, helperPaths('/h'))
  assert.equal(env.DATABASE_URL, undefined)
  assert.equal(env.JWT_SECRET, undefined)
  assert.equal(env.SURGICALAI_PICKER_PORT, String(HELPER_PORT))
  assert.equal(env.SURGICALAI_PICKER_TOKEN_FILE, '/h/.surgicalai/folder-helper-token')
  assert.equal(env.SURGICALAI_LOCAL_AGENT_TOKEN_FILE, '/h/.surgicalai/local-agent-token')
})

test('ensureToken creates a 0600 token once and keeps an existing one', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'helper-tok-'))
  const file = path.join(dir, 'sub', 'tok')
  assert.equal(ensureToken(file), true)
  const first = fs.readFileSync(file, 'utf8')
  assert.ok(first.trim().length >= 32)
  assert.equal(fs.statSync(file).mode & 0o777, 0o600)
  assert.equal(ensureToken(file), false)
  assert.equal(fs.readFileSync(file, 'utf8'), first)
})

test('startHelper reuses a helper that already answers', async () => {
  const res = await startHelper({ resourcesPath: '/nope', home: '/nope', probe: async () => true })
  assert.deepEqual(res, { started: false, reused: true })
})

test('startHelper reports a missing bundle instead of throwing', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'helper-home-'))
  const res = await startHelper({ resourcesPath: '/nope', home, probe: async () => false })
  assert.equal(res.started, false)
  assert.equal(res.error, 'helper not bundled')
})
