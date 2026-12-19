import fs from 'node:fs'
import { open, readFile } from 'node:fs/promises'
import http from 'node:http'
import net from 'node:net'
import path from 'node:path'
import { spawn, execSync } from 'node:child_process'
import {
  PORT,
  backendCommand,
  buildBackendEnv,
  isOurServer,
} from './serverCore.mjs'

const LOG_MAX = 10 * 1024 * 1024
const HEALTH_URL = `http://127.0.0.1:${PORT}/api/health`

let child = null
let logPath = ''
let pidPath = ''

function rotateLog(file) {
  try {
    const st = fs.statSync(file)
    if (st.size <= LOG_MAX) return file
    const rotated = `${file}.1`
    if (fs.existsSync(rotated)) fs.unlinkSync(rotated)
    fs.renameSync(file, rotated)
  } catch { /* new */ }
  return file
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

function portBusy(port) {
  return new Promise((resolve) => {
    const srv = net.createServer()
    srv.once('error', () => resolve(true))
    srv.once('listening', () => {
      srv.close(() => resolve(false))
    })
    srv.listen(port, '127.0.0.1')
  })
}

function psCommand(pid) {
  try {
    return execSync(`ps -o command= -p ${pid}`, { encoding: 'utf8' }).trim()
  } catch {
    return ''
  }
}

async function tailLog(file, lines = 40) {
  try {
    const text = await readFile(file, 'utf8')
    return text.split('\n').slice(-lines).join('\n')
  } catch {
    return ''
  }
}

export async function killStale(stateDir) {
  pidPath = path.join(stateDir, 'server.pid')
  try {
    const raw = await readFile(pidPath, 'utf8')
    const pid = Number.parseInt(raw.trim(), 10)
    if (pid > 0) {
      try {
        process.kill(pid, 0)
        if (isOurServer(psCommand(pid))) {
          process.kill(pid, 'SIGTERM')
          for (let i = 0; i < 30; i++) {
            try {
              process.kill(pid, 0)
              await sleep(100)
            } catch {
              break
            }
          }
          try {
            process.kill(pid, 'SIGKILL')
          } catch { /* gone */ }
        }
      } catch { /* not running */ }
    }
  } catch { /* no pid file */ }
  try {
    fs.unlinkSync(pidPath)
  } catch { /* */ }
  if (await portBusy(PORT)) {
    return { ok: false, error: `Another program is using port ${PORT}` }
  }
  return { ok: true }
}

export function startBackend({ resourcesPath, stateDir, logFile, bridgeTokenFile }) {
  logPath = rotateLog(logFile)
  pidPath = path.join(stateDir, 'server.pid')
  const { cmd, args, cwd } = backendCommand(resourcesPath)
  const fd = fs.openSync(logPath, 'a')
  const ollamaApp = path.join(resourcesPath, 'Ollama.app')
  const ripgrep = path.join(resourcesPath, 'bin', 'rg')
  const env = buildBackendEnv(process.env, {
    stateDir,
    bridgeTokenFile,
    ollamaApp: fs.existsSync(ollamaApp) ? ollamaApp : '',
    ripgrep: fs.existsSync(ripgrep) ? ripgrep : '',
  })
  // The packaged verifier uses Electron's Node runtime, not a project's binaries.
  if (fs.existsSync(path.join(resourcesPath, 'backend/vendor/typescript/lib/typescript.js'))) {
    env.SURGICALAI_COMPILER_ELECTRON = process.execPath
  }
  child = spawn(cmd, args, {
    cwd,
    env,
    stdio: ['ignore', fd, fd],
    detached: false,
  })
  fs.writeFileSync(pidPath, String(child.pid), 'utf8')
  child.on('exit', () => {
    if (child?.pid) {
      try { fs.unlinkSync(pidPath) } catch { /* */ }
    }
  })
  return child
}

export async function waitForHealth(proc, timeoutMs = 90000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (proc.exitCode != null) {
      const tail = await tailLog(logPath)
      throw new Error(`Server exited (code ${proc.exitCode}).\n${tail}`)
    }
    const ok = await new Promise((resolve) => {
      const req = http.get(HEALTH_URL, (res) => {
        res.resume()
        resolve(res.statusCode === 200)
      })
      req.on('error', () => resolve(false))
      req.setTimeout(2000, () => {
        req.destroy()
        resolve(false)
      })
    })
    if (ok) return
    await sleep(300)
  }
  const tail = await tailLog(logPath)
  throw new Error(`Server did not start in time.\n${tail}`)
}

export function stopBackend() {
  const proc = child
  if (!proc || proc.exitCode != null) return
  proc.kill('SIGTERM')
  setTimeout(() => {
    try {
      if (proc.exitCode == null) proc.kill('SIGKILL')
    } catch { /* */ }
  }, 3000)
}

export function forceKill() {
  const proc = child
  if (proc && proc.exitCode == null) {
    try {
      proc.kill('SIGKILL')
    } catch { /* */ }
  }
  try {
    if (pidPath) fs.unlinkSync(pidPath)
  } catch { /* */ }
}

export async function appendLogLine(file, line) {
  const h = await open(file, 'a')
  try {
    await h.write(`${line}\n`)
  } finally {
    await h.close()
  }
}