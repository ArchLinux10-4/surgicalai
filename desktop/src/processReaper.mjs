/** Kill agent process groups registered before the backend is SIGKILL'd on quit. */
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'

const REGISTRY = 'agent-processes.json'

function readRegistry(stateDir) {
  const file = path.join(stateDir, REGISTRY)
  try {
    const data = JSON.parse(fs.readFileSync(file, 'utf8'))
    return Array.isArray(data) ? data : []
  } catch {
    return []
  }
}

function writeRegistry(stateDir, entries) {
  const file = path.join(stateDir, REGISTRY)
  fs.writeFileSync(file, JSON.stringify(entries), 'utf8')
}

function pidLstart(pid) {
  try {
    return execFileSync('ps', ['-p', String(pid), '-o', 'lstart='], { encoding: 'utf8' }).trim()
  } catch {
    return ''
  }
}

/**
 * @param {string} stateDir
 * @param {{ process?: typeof import('node:process') }} deps
 */
export function reapAgentProcesses(stateDir, deps = {}) {
  const proc = deps.process || process
  const entries = readRegistry(stateDir)
  if (!entries.length) return 0
  let killed = 0
  for (const entry of entries) {
    const pid = Number(entry.pid)
    const pgid = Number(entry.pgid || pid)
    const expected = String(entry.lstart || '').trim()
    if (!pid) continue
    const current = pidLstart(pid)
    if (!current || (expected && current !== expected)) continue
    try {
      proc.kill(-pgid, 'SIGTERM')
      killed += 1
    } catch {
      try {
        proc.kill(pid, 'SIGTERM')
        killed += 1
      } catch {
        /* gone */
      }
    }
  }
  const deadline = Date.now() + 500
  while (Date.now() < deadline) {
    const alive = entries.some((e) => pidLstart(Number(e.pid)))
    if (!alive) break
  }
  for (const entry of entries) {
    const pid = Number(entry.pid)
    const pgid = Number(entry.pgid || pid)
    if (!pid || !pidLstart(pid)) continue
    try {
      proc.kill(-pgid, 'SIGKILL')
    } catch {
      try {
        proc.kill(pid, 'SIGKILL')
      } catch {
        /* gone */
      }
    }
  }
  writeRegistry(stateDir, [])
  return killed
}