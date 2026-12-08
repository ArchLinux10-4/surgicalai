import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { BOOT_FAILED, ROLLED_BACK } from '../src/bootMarkers.mjs'
import { swapScript, swapScriptForTest } from '../src/macUpdateInstall.mjs'

function writeStubs(home) {
  const bin = path.join(home, 'bin')
  fs.mkdirSync(bin, { recursive: true })
  fs.mkdirSync(path.join(home, 'Library/Logs/SurgicalAI'), { recursive: true })
  const stub = (name, body) => {
    fs.writeFileSync(path.join(bin, name), `#!/bin/bash\n${body}\n`, { mode: 0o755 })
  }
  stub('open', 'exit 0')
  stub('osascript', 'exit 0')
  stub('xattr', 'exit 0')
  stub('pkill', 'exit 0')
  stub('pgrep', 'exit 0')
  return bin
}

function layoutApp(home) {
  const stateDir = path.join(home, 'state')
  fs.mkdirSync(stateDir, { recursive: true })
  const dest = path.join(home, 'Apps/SurgicalAI.app')
  const src = path.join(home, 'staged/SurgicalAI.app')
  for (const p of [dest, src]) {
    fs.mkdirSync(path.join(p, 'Contents/MacOS'), { recursive: true })
    fs.writeFileSync(path.join(p, 'Contents/MacOS/SurgicalAI'), '#!/bin/sh\ntrue\n', { mode: 0o755 })
  }
  return { stateDir, dest, src }
}

test('swapScript enforces INSTALL_DEST in production', () => {
  assert.throws(() => swapScript({
    pid: 1,
    dest: '/tmp/x.app',
    src: '/tmp/SurgicalAI.app',
    stateDir: '/tmp',
    to: '1.0.0',
  }))
})

test('sandbox: boot-failed rolls back and writes update-rolled-back.json', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-swap-'))
  const bin = writeStubs(home)
  const { stateDir, dest, src } = layoutApp(home)
  const scriptPath = path.join(home, 'swap.sh')
  fs.writeFileSync(
    scriptPath,
    swapScriptForTest({ pid: 999999, dest, src, stateDir, to: '0.2.0' }),
    { mode: 0o755 },
  )
  const child = spawn('bash', [scriptPath], {
    env: {
      ...process.env,
      HOME: home,
      PATH: `${bin}:${process.env.PATH}`,
      SAI_WATCH_SECONDS: '8',
      SAI_PID_WAIT: '1',
      SAI_POLL_INTERVAL: '1',
    },
    stdio: 'ignore',
  })
  await new Promise((r) => setTimeout(r, 2000))
  fs.writeFileSync(path.join(stateDir, BOOT_FAILED), JSON.stringify({ at: 't' }))
  await new Promise((resolve) => child.on('close', resolve))
  assert.ok(fs.existsSync(path.join(stateDir, ROLLED_BACK)))
  fs.rmSync(home, { recursive: true, force: true })
})