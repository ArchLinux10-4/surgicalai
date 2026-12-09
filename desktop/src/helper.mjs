// The Mac helper runs commands and the folder dialog for the agent tools.
// The packaged app starts its own copy so run_local works without Docker or a
// LaunchAgent. If something already answers on the helper port (for example the
// LaunchAgent from docker-rebuild-local.sh) the app reuses it and starts nothing.
import crypto from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { spawn } from 'node:child_process'

export const HELPER_PORT = 18765
const HEALTH_URL = `http://127.0.0.1:${HELPER_PORT}/health`

let child = null

export function helperPaths(home = os.homedir()) {
  const dir = path.join(home, '.surgicalai')
  return {
    dir,
    pickerToken: path.join(dir, 'folder-helper-token'),
    localToken: path.join(dir, 'local-agent-token'),
    log: path.join(dir, 'folder-helper.log'),
  }
}

export function helperCommand(resourcesPath) {
  return {
    cmd: path.join(resourcesPath, 'python', 'bin', 'python3'),
    args: [path.join(resourcesPath, 'helper', 'macos-folder-helper.py')],
    cwd: path.join(resourcesPath, 'helper'),
  }
}

export function buildHelperEnv(base, paths) {
  const env = { ...base }
  delete env.DATABASE_URL
  delete env.JWT_SECRET
  env.SURGICALAI_PICKER_TOKEN_FILE = paths.pickerToken
  env.SURGICALAI_LOCAL_AGENT_TOKEN_FILE = paths.localToken
  env.SURGICALAI_PICKER_PORT = String(HELPER_PORT)
  env.PYTHONDONTWRITEBYTECODE = '1'
  env.PYTHONNOUSERSITE = '1'
  return env
}

/** Create a missing or empty token file, owner-only. Existing tokens are kept. */
export function ensureToken(file, fsImpl = fs) {
  try {
    if (fsImpl.statSync(file).size > 0) return false
  } catch { /* missing */ }
  fsImpl.mkdirSync(path.dirname(file), { recursive: true })
  fsImpl.writeFileSync(file, `${crypto.randomBytes(32).toString('base64url')}\n`, { mode: 0o600 })
  fsImpl.chmodSync(file, 0o600)
  return true
}

export function probeHelper(timeoutMs = 800) {
  return new Promise((resolve) => {
    const req = http.get(HEALTH_URL, (res) => {
      res.resume()
      resolve(res.statusCode === 200)
    })
    req.on('error', () => resolve(false))
    req.setTimeout(timeoutMs, () => {
      req.destroy()
      resolve(false)
    })
  })
}

/**
 * Start the bundled helper unless one is already answering.
 * Returns { started, reused, error? }. Never throws: a missing helper only
 * means run_local is not offered.
 */
export async function startHelper({ resourcesPath, home = os.homedir(), probe = probeHelper }) {
  try {
    if (await probe()) return { started: false, reused: true }
    const paths = helperPaths(home)
    const { cmd, args, cwd } = helperCommand(resourcesPath)
    if (!fs.existsSync(args[0])) return { started: false, reused: false, error: 'helper not bundled' }
    ensureToken(paths.pickerToken)
    ensureToken(paths.localToken)
    const fd = fs.openSync(paths.log, 'a')
    child = spawn(cmd, args, {
      cwd,
      env: buildHelperEnv(process.env, paths),
      stdio: ['ignore', fd, fd],
      detached: false,
    })
    child.on('exit', () => { child = null })
    return { started: true, reused: false }
  } catch (err) {
    return { started: false, reused: false, error: String(err?.message || err) }
  }
}

export function stopHelper() {
  const proc = child
  child = null
  if (!proc || proc.exitCode != null) return
  try {
    proc.kill('SIGTERM')
  } catch { /* gone */ }
}
