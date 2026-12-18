import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { APP_VISIBLE, BOOT_FAILED, BOOT_OK, ROLLED_BACK } from '../src/bootMarkers.mjs'
import { swapScript, swapScriptForTest } from '../src/macUpdateInstall.mjs'
import { readProgress } from '../src/updateProgress.mjs'

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

// Fake `open`, `osascript` and friends. `mv` is wrapped so every progress write
// is also appended to a history file, making the phase order exact rather than
// something a poll might miss.
function writeStubs(home) {
  const bin = path.join(home, 'bin')
  fs.mkdirSync(bin, { recursive: true })
  fs.mkdirSync(path.join(home, 'Library/Logs/SurgicalAI'), { recursive: true })
  const stub = (name, body) => {
    fs.writeFileSync(path.join(bin, name), `#!/bin/bash\n${body}\n`, { mode: 0o755 })
  }
  stub('open', `echo "$1 appVisible=$([[ -e "$SAI_STATE/${APP_VISIBLE}" ]] && echo yes || echo no) bootOk=$([[ -e "$SAI_STATE/${BOOT_OK}" ]] && echo yes || echo no) bootFailed=$([[ -e "$SAI_STATE/${BOOT_FAILED}" ]] && echo yes || echo no)" >> "$HOME/opened.log"\nexit 0`)
  stub('osascript', 'echo "$*" >> "$HOME/osascript.log"\nexit 0')
  stub('xattr', 'echo "$*" >> "$HOME/xattr.log"\nexit 0')
  stub('pkill', 'exit 0')
  stub('pgrep', 'exit 0')
  stub('mv', 'for a in "$@"; do case "$a" in *.json.sh) cat "$a" >> "$HOME/progress-history.log" ;; esac; done\nexec /bin/mv "$@"')
  return bin
}

function layoutApp(home, { withSrc = true, withDest = true } = {}) {
  const stateDir = path.join(home, 'state')
  fs.mkdirSync(stateDir, { recursive: true })
  const dest = path.join(home, 'Apps/SurgicalAI.app')
  const src = path.join(home, 'staged/SurgicalAI.app')
  const make = (dir, label) => {
    fs.mkdirSync(path.join(dir, 'Contents/MacOS'), { recursive: true })
    fs.writeFileSync(path.join(dir, 'Contents/MacOS/SurgicalAI'), '#!/bin/sh\ntrue\n', { mode: 0o755 })
    fs.writeFileSync(path.join(dir, 'Contents/version'), label)
  }
  fs.mkdirSync(path.dirname(dest), { recursive: true })
  if (withDest) make(dest, 'OLD')
  if (withSrc) make(src, 'NEW')
  return { stateDir, dest, src, prev: path.join(stateDir, 'previous-app/SurgicalAI.app') }
}

function sandbox(options = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-swap-'))
  const bin = writeStubs(home)
  const layout = layoutApp(home, options)
  const progressFile = path.join(home, 'progress.json')
  const history = path.join(home, 'progress-history.log')
  const read = (name) => {
    try {
      return fs.readFileSync(path.join(home, name), 'utf8')
    } catch {
      return ''
    }
  }
  return {
    home,
    bin,
    ...layout,
    progressFile,
    log: () => read('Library/Logs/SurgicalAI/update.log'),
    opened: () => read('opened.log'),
    osascript: () => read('osascript.log'),
    // Every progress write the script made, in order.
    phases: () => read('progress-history.log').split('\n').filter(Boolean).map((line) => JSON.parse(line)),
    historyReady: (phase) => read('progress-history.log').includes(`"phase":"${phase}"`),
    cleanup: () => fs.rmSync(home, { recursive: true, force: true }),
    history,
  }
}

function start(box, { to = '0.2.0', env = {}, progress = true } = {}) {
  const script = path.join(box.home, 'swap.sh')
  fs.writeFileSync(
    script,
    swapScriptForTest({
      pid: 999999,
      dest: box.dest,
      src: box.src,
      stateDir: box.stateDir,
      to,
      progressFile: progress ? box.progressFile : '',
    }),
    { mode: 0o755 },
  )
  const child = spawn('bash', [script], {
    env: {
      ...process.env,
      HOME: box.home,
      PATH: `${box.bin}:${process.env.PATH}`,
      SAI_STATE: box.stateDir,
      SAI_WATCH_SECONDS: '15',
      SAI_PID_WAIT: '1',
      SAI_POLL_INTERVAL: '1',
      ...env,
    },
    stdio: 'ignore',
  })
  const closed = new Promise((resolve) => child.on('close', resolve))
  return { child, closed }
}

async function until(check, label, ms = 10_000) {
  const stop = Date.now() + ms
  while (Date.now() < stop) {
    if (check()) return
    await sleep(20)
  }
  throw new Error(`timed out waiting for ${label}`)
}

const names = (box) => box.phases().map((p) => p.phase)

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
  const box = sandbox()
  const run = start(box)
  await until(() => box.historyReady('starting'), 'the new app to be launched')
  fs.writeFileSync(path.join(box.stateDir, BOOT_FAILED), JSON.stringify({ at: 't' }))
  assert.equal(await run.closed, 0)
  assert.ok(fs.existsSync(path.join(box.stateDir, ROLLED_BACK)))
  assert.equal(fs.readFileSync(path.join(box.dest, 'Contents/version'), 'utf8'), 'OLD') // old app is back
  assert.deepEqual(names(box), ['closing', 'installing', 'restarting', 'starting', 'rolled-back'])
  box.cleanup()
})

test('sandbox: a good update is renamed into place and reported step by step', async () => {
  const box = sandbox()
  const run = start(box)
  await until(() => box.historyReady('starting'), 'the new app to be launched')
  fs.writeFileSync(path.join(box.stateDir, BOOT_OK), JSON.stringify({ version: '0.2.0' }))
  assert.equal(await run.closed, 0)
  assert.deepEqual(names(box), ['closing', 'installing', 'restarting', 'starting', 'done'])
  assert.ok(box.phases().every((p) => p.v === 1 && p.to === '0.2.0' && p.pid > 0 && p.at > 0))
  assert.equal(readProgress(box.progressFile).phase, 'done')
  // New app in place, old one kept for rollback, staged copy consumed by the rename.
  assert.equal(fs.readFileSync(path.join(box.dest, 'Contents/version'), 'utf8'), 'NEW')
  assert.equal(fs.readFileSync(path.join(box.prev, 'Contents/version'), 'utf8'), 'OLD')
  assert.equal(fs.existsSync(box.src), false)
  assert.match(box.log(), /installed by rename/)
  assert.match(box.opened(), new RegExp(`^${box.dest.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} `))
  box.cleanup()
})

test('sandbox: when a rename is not possible the app is copied instead', async () => {
  const box = sandbox()
  const run = start(box, { env: { SAI_FORCE_COPY: '1' } })
  await until(() => box.historyReady('starting'), 'the new app to be launched')
  fs.writeFileSync(path.join(box.stateDir, BOOT_OK), JSON.stringify({ version: '0.2.0' }))
  assert.equal(await run.closed, 0)
  assert.equal(fs.readFileSync(path.join(box.dest, 'Contents/version'), 'utf8'), 'NEW')
  assert.equal(fs.existsSync(box.src), true) // copied, not moved
  assert.doesNotMatch(box.log(), /installed by rename/)
  assert.deepEqual(names(box), ['closing', 'installing', 'restarting', 'starting', 'done'])
  box.cleanup()
})

test('sandbox: markers from an earlier update are gone before the new app opens', async () => {
  const box = sandbox()
  for (const name of [APP_VISIBLE, BOOT_OK, BOOT_FAILED]) {
    fs.writeFileSync(path.join(box.stateDir, name), JSON.stringify({ version: '0.2.0' }))
  }
  const run = start(box)
  await until(() => box.historyReady('starting'), 'the new app to be launched')
  // The stub `open` recorded what it could see the moment the app was launched.
  assert.match(box.opened(), /appVisible=no bootOk=no bootFailed=no/)
  fs.writeFileSync(path.join(box.stateDir, BOOT_OK), JSON.stringify({ version: '0.2.0' }))
  await run.closed
  box.cleanup()
})

test('sandbox: a missing update is reported and the current app is left alone', async () => {
  const box = sandbox({ withSrc: false })
  const run = start(box)
  assert.equal(await run.closed, 1)
  assert.deepEqual(names(box), ['closing', 'failed'])
  assert.equal(box.phases().at(-1).reason, 'missing-update')
  assert.equal(fs.readFileSync(path.join(box.dest, 'Contents/version'), 'utf8'), 'OLD')
  assert.match(box.osascript(), /could not be found/)
  box.cleanup()
})

test('sandbox: if the current app cannot be backed up nothing is replaced', async () => {
  const box = sandbox({ withDest: false })
  const run = start(box)
  assert.equal(await run.closed, 1)
  assert.deepEqual(names(box), ['closing', 'installing', 'failed'])
  assert.equal(box.phases().at(-1).reason, 'backup')
  assert.equal(fs.existsSync(box.src), true)
  assert.match(box.osascript(), /Could not back up/)
  box.cleanup()
})

test('sandbox: without an update window the script behaves exactly as before', async () => {
  const box = sandbox()
  const run = start(box, { progress: false })
  await until(() => box.opened().length > 0, 'the new app to be launched')
  fs.writeFileSync(path.join(box.stateDir, BOOT_OK), JSON.stringify({ version: '0.2.0' }))
  assert.equal(await run.closed, 0)
  assert.equal(fs.existsSync(box.progressFile), false)
  assert.equal(box.phases().length, 0)
  assert.equal(fs.readFileSync(path.join(box.dest, 'Contents/version'), 'utf8'), 'NEW')
  box.cleanup()
})
