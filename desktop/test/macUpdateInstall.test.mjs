import assert from 'node:assert/strict'
import { execFile as execFileCb } from 'node:child_process'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { promisify } from 'node:util'
import { readFile, rm } from 'node:fs/promises'
import { dirname } from 'node:path'
import {
  APP_VISIBLE,
  BOOT_FAILED,
  BOOT_OK,
} from '../src/bootMarkers.mjs'
import {
  HELPER_SKIP_RESOURCES,
  INSTALL_DEST,
  appBundleOf,
  assertDownloadUrl,
  buildHelperBundle,
  downloadToFile,
  installMacUpdate,
  mountPointFromHdiutil,
  pruneUpdateWork,
  startUpdaterHelper,
  swapScript,
} from '../src/macUpdateInstall.mjs'
import { HELPER_FLAG, readProgress } from '../src/updateProgress.mjs'

const URL_OK = 'https://github.com/ArchLinux10-4/surgicalai/releases/download/mac-v0.1.5/SurgicalAI-0.1.5-arm64.dmg'
const quiet = () => {}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const dedupe = (list) => list.filter((item, i) => item !== list[i - 1])
const tmp = (prefix = 'sai-install-') => fs.mkdtempSync(path.join(os.tmpdir(), prefix))

// Stand-ins for the system tools: the dmg "mounts", the app "copies", nothing else runs.
function toolbox(extra = {}) {
  return async (command, args) => {
    if (extra[command]) {
      const handled = await extra[command](args)
      if (handled !== undefined) return handled
    }
    if (command === 'hdiutil' && args[0] === 'attach') return { stdout: '/dev/disk9 /Volumes/SurgicalAI' }
    if (command === 'find') return { stdout: '/Volumes/SurgicalAI/SurgicalAI.app' }
    return {}
  }
}

// Remember where the work folder is so the test can clean up after itself.
function cleanupWork(t, execFileImpl) {
  return async (command, args, ...rest) => {
    if (command === 'hdiutil' && args[0] === 'attach') t.after(() => rm(dirname(args.at(-1)), { recursive: true, force: true }))
    return execFileImpl(command, args, ...rest)
  }
}

test('accepts only this repo arm64 dmg', () => {
  assert.doesNotThrow(() => assertDownloadUrl(URL_OK))
  assert.throws(() => assertDownloadUrl('https://example.com/SurgicalAI-0.1.5-arm64.dmg'))
  assert.throws(() => assertDownloadUrl(
    'https://github.com/ArchLinux10-4/surgicalai/releases/download/mac-v0.1.5/other.dmg',
  ))
})

test('mountPointFromHdiutil reads the volume path', () => {
  const out = [
    '/dev/disk4           GUID_partition_scheme',
    '/dev/disk4s1         Apple_APFS',
    '/dev/disk5           APFS Volume  /Volumes/SurgicalAI 0.1.5',
  ].join('\n')
  assert.equal(mountPointFromHdiutil(out), '/Volumes/SurgicalAI 0.1.5')
  assert.equal(mountPointFromHdiutil('no volume'), '')
})

test('swapScript installs only Applications, renames into place and reports every step', () => {
  const script = swapScript({
    pid: 42,
    dest: INSTALL_DEST,
    src: '/tmp/surgicalai-update-x/SurgicalAI.app',
    stateDir: '/tmp/surgicalai-state',
    to: '0.1.21',
    progressFile: '/tmp/surgicalai-update-x/progress.json',
  })
  assert.match(script, /\/Applications\/SurgicalAI\.app/)
  assert.match(script, /xattr -d com\.apple\.quarantine/)
  assert.match(script, /^open /m)
  assert.match(script, /mv "\$src" "\$dest"/) // same-volume rename is the fast path
  assert.match(script, /ditto "\$src" "\$dest"/) // and a copy remains for anything else
  assert.match(script, /progress closing\n[\s\S]*progress installing\n[\s\S]*progress restarting\nopen "\$dest"\nprogress starting\n/)
  for (const phase of ['done', 'rolled-back', 'failed missing-update', 'failed backup', 'failed install']) {
    assert.match(script, new RegExp(`progress ${phase}`))
  }
  assert.match(script, /progressFile='\/tmp\/surgicalai-update-x\/progress\.json'/)
  // The window marker is cleared before the new app opens, like the boot markers.
  assert.match(script, new RegExp(`${APP_VISIBLE.replace('.', '\\.')}`))
  assert.match(script, /rm -f "\$bootOk" "\$bootFailed" "\$appVisible"/)
})

test('swapScript refuses anything but the real app and a clean progress path', () => {
  const base = { pid: 1, dest: INSTALL_DEST, src: '/tmp/SurgicalAI.app', stateDir: '/tmp/s', to: '1.0.0' }
  assert.throws(() => swapScript({ ...base, pid: '42; rm -rf /' }))
  assert.throws(() => swapScript({ ...base, dest: '/tmp/SurgicalAI.app' }))
  assert.throws(() => swapScript({ ...base, src: '/tmp/Other.app' }))
  assert.throws(() => swapScript({ ...base, progressFile: 'relative/progress.json' }))
  assert.throws(() => swapScript({ ...base, progressFile: '/tmp/p.json\nrm -rf /' }))
  assert.doesNotThrow(() => swapScript({ ...base, progressFile: '' }))
})

test('the update moves through download and unpacking before the app quits', async (t) => {
  const stages = []
  await installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    onStatus: (stage) => stages.push(stage),
    quit: () => stages.push('quit'),
  }, {
    log: quiet,
    startHelper: async () => null,
    fetchImpl: async () => {
      assert.deepEqual(stages, ['downloading'])
      return new Response('mock dmg')
    },
    execFile: cleanupWork(t, toolbox({
      hdiutil: async (args) => {
        if (args[0] !== 'attach') return undefined
        const dmg = args.at(-1)
        assert.equal(await readFile(dmg, 'utf8'), 'mock dmg')
        assert.deepEqual(dedupe(stages), ['downloading', 'preparing'])
        return undefined
      },
    })),
    spawn: () => ({ unref() {} }),
  })
  assert.deepEqual(dedupe(stages), ['downloading', 'preparing', 'closing', 'quit'])
})

test('a download reports bytes and a percentage and finishes at 100', async () => {
  const dir = tmp()
  const file = path.join(dir, 'update.dmg')
  const seen = []
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(400))
      controller.enqueue(new Uint8Array(600))
      controller.close()
    },
  })
  await downloadToFile(URL_OK, file, async () => new Response(body, { headers: { 'content-length': '1000' } }), (received, total) => {
    seen.push([received, total])
  })
  assert.deepEqual(seen.at(-1), [1000, 1000])
  assert.ok(seen.every(([received, total]) => total === 1000 && received <= 1000))
  assert.ok(seen.every(([received], i) => i === 0 || received >= seen[i - 1][0]))
  assert.equal(fs.statSync(file).size, 1000)
  fs.rmSync(dir, { recursive: true, force: true })
})

test('a download of unknown size says so rather than inventing a percentage', async (t) => {
  const infos = []
  await installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    onStatus: (stage, info) => stage === 'downloading' && infos.push(info),
    quit() {},
  }, {
    log: quiet,
    startHelper: async () => null,
    fetchImpl: async () => new Response('0123456789'),
    execFile: cleanupWork(t, toolbox()),
    spawn: () => ({ unref() {} }),
  })
  const last = infos.at(-1)
  assert.equal(last.received, 10)
  assert.equal(last.total, null)
  assert.equal(last.percent, null)
})

test('the installer passes real download progress to the window', async (t) => {
  const percents = []
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(250))
      controller.enqueue(new Uint8Array(750))
      controller.close()
    },
  })
  await installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    onStatus: (stage, info) => stage === 'downloading' && percents.push(info.percent),
    quit() {},
  }, {
    log: quiet,
    startHelper: async () => null,
    fetchImpl: async () => new Response(body, { headers: { 'content-length': '1000' } }),
    execFile: cleanupWork(t, toolbox()),
    spawn: () => ({ unref() {} }),
  })
  assert.equal(percents[0], 0)
  assert.equal(percents.at(-1), 100)
  assert.ok(percents.every((p, i) => i === 0 || p >= percents[i - 1]))
})

test('unpacking reports how much of the app has been copied', async (t) => {
  const percents = []
  let stagedKb = 0
  await installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    onStatus: (stage, info) => stage === 'preparing' && percents.push(info.percent),
    quit() {},
  }, {
    log: quiet,
    pollMs: 5,
    startHelper: async () => null,
    fetchImpl: async () => new Response('x'),
    execFile: cleanupWork(t, toolbox({
      du: (args) => ({ stdout: `${args[1].startsWith('/Volumes') ? 1000 : stagedKb}\t${args[1]}\n` }),
      ditto: async () => {
        for (const kb of [100, 400, 990]) {
          stagedKb = kb
          await sleep(40)
        }
        return {}
      },
    })),
    spawn: () => ({ unref() {} }),
  })
  const real = percents.filter((p) => p != null)
  assert.ok(real.length >= 3, `saw ${JSON.stringify(percents)}`)
  assert.ok(real.every((p, i) => p >= 1 && (i === 0 || p >= real[i - 1])))
  // While files are still being copied it never claims to be finished...
  assert.ok(real.slice(0, -1).every((p) => p <= 99), `saw ${JSON.stringify(percents)}`)
  assert.ok(real.includes(99))
  // ...and says 100 only once the copy is really done.
  assert.equal(real.at(-1), 100)
})

test('the app hands over to the update window before it quits', async (t) => {
  const order = []
  const stateDir = tmp('sai-state-')
  for (const name of [BOOT_OK, BOOT_FAILED, APP_VISIBLE]) fs.writeFileSync(path.join(stateDir, name), '{"version":"0.1.5"}')
  let progressFile
  let spawned
  const helper = {
    pid: 123,
    ready: async () => { order.push('ready'); return true },
    kill: () => order.push('kill'),
  }
  await installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    fromVersion: '0.1.4',
    stateDir,
    getPosition: () => ({ x: 10, y: 20 }),
    quit: () => order.push('quit'),
  }, {
    log: quiet,
    startHelper: async (options) => {
      order.push('helper')
      progressFile = options.progressFile
      assert.deepEqual(options.position, { x: 10, y: 20 })
      assert.equal(options.stateDir, stateDir)
      assert.equal(options.version, '0.1.5')
      return helper
    },
    fetchImpl: async () => {
      order.push('fetch')
      return new Response('x')
    },
    execFile: cleanupWork(t, toolbox()),
    spawn: (command, args) => {
      order.push(`spawn ${command}`)
      spawned = args
      return { unref() {} }
    },
  })
  // Download and unpack happen with the in-app window alone. Only when everything is
  // ready does the update window start, and the app quits once it is on screen.
  assert.deepEqual(order, ['fetch', 'helper', 'ready', 'spawn bash', 'quit'])
  // Markers from an earlier update must not tell the window that the new app is already up.
  assert.deepEqual(fs.readdirSync(stateDir), [])
  assert.equal(readProgress(progressFile).phase, 'closing')
  assert.equal(readProgress(progressFile).to, '0.1.5')
  // The script was written for the same progress file.
  const script = fs.readFileSync(spawned[0], 'utf8')
  assert.ok(script.includes(`progressFile='${progressFile}'`))
  fs.rmSync(stateDir, { recursive: true, force: true })
})

test('an update window that cannot start never stops the update', async (t) => {
  for (const startHelper of [async () => null, async () => { throw new Error('boom') }, () => { throw new Error('sync boom') }]) {
    let quit = false
    await installMacUpdate({ url: URL_OK, version: '0.1.5', quit: () => { quit = true } }, {
      log: quiet,
      startHelper,
      fetchImpl: async () => new Response('x'),
      execFile: cleanupWork(t, toolbox()),
      spawn: () => ({ unref() {} }),
    })
    assert.equal(quit, true)
  }
})

test('a failed install after the window is up cancels it, stops it and tidies up', async (t) => {
  const seen = {}
  const helper = {
    ready: async () => true,
    kill() {
      seen.killed = true
      seen.phase = readProgress(seen.file)?.phase
    },
  }
  await assert.rejects(installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    quit: () => { throw new Error('must not quit') },
  }, {
    log: quiet,
    startHelper: async (options) => {
      seen.file = options.progressFile
      return helper
    },
    fetchImpl: async () => new Response('x'),
    execFile: cleanupWork(t, toolbox()),
    spawn: () => { throw new Error('could not start the swap script') },
  }), /could not start the swap script/)
  assert.equal(seen.killed, true)
  assert.equal(seen.phase, 'cancelled') // the window is told to leave before anything is deleted
  assert.equal(fs.existsSync(path.dirname(seen.file)), false)
})

test('a failed download never starts an update window and leaves nothing behind', async () => {
  const workFolder = /^surgicalai-update-[A-Za-z0-9]{6}$/
  const existing = () => fs.readdirSync(os.tmpdir()).filter((name) => workFolder.test(name))
  const before = new Set(existing())
  let started = false
  let mine = []
  await assert.rejects(installMacUpdate({
    url: URL_OK,
    version: '0.1.5',
    quit: () => { throw new Error('must not quit') },
  }, {
    log: quiet,
    startHelper: async () => { started = true; return null },
    fetchImpl: async () => {
      mine = existing().filter((name) => !before.has(name)) // the folder this run just made
      return new Response('nope', { status: 500 })
    },
  }), /Download failed \(HTTP 500\)/)
  assert.equal(started, false)
  assert.equal(mine.length, 1)
  assert.equal(fs.existsSync(path.join(os.tmpdir(), mine[0])), false)
})

test('the new app is only scrubbed of quarantine when it carries it', async (t) => {
  for (const carries of [false, true]) {
    const calls = []
    await installMacUpdate({ url: URL_OK, version: '0.1.5', quit() {} }, {
      log: quiet,
      startHelper: async () => null,
      fetchImpl: async () => new Response('x'),
      execFile: cleanupWork(t, toolbox({
        xattr: (args) => {
          calls.push(args)
          if (args[0] === '-p' && !carries) throw new Error('No such xattr')
          return undefined
        },
      })),
      spawn: () => ({ unref() {} }),
    })
    const stripped = calls.filter((args) => args[0] === '-dr')
    assert.equal(stripped.length, carries ? 1 : 0)
    if (carries) assert.deepEqual(stripped[0].slice(0, 2), ['-dr', 'com.apple.quarantine'])
  }
})

// A stand-in for an installed app: the runtime parts and the big payload.
function fakeInstalledApp(root) {
  const app = path.join(root, 'SurgicalAI.app')
  const put = (rel, body = 'x', mode) => {
    const file = path.join(app, rel)
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, body, { mode })
  }
  put('Contents/Info.plist')
  put('Contents/PkgInfo')
  put('Contents/MacOS/SurgicalAI', '#!/bin/sh\n', 0o755)
  put('Contents/Frameworks/Electron Framework.framework/Electron Framework')
  put('Contents/_CodeSignature/CodeResources')
  put('Contents/Resources/icon.icns')
  put('Contents/Resources/app/package.json')
  put('Contents/Resources/app/src/main.mjs')
  fs.mkdirSync(path.join(app, 'Contents/Resources/de.lproj'), { recursive: true })
  for (const big of HELPER_SKIP_RESOURCES) put(`Contents/Resources/${big}/payload.bin`)
  return app
}

// `cp -cRp src... dir`, done in JavaScript so the test needs no real APFS.
function fakeCp(args) {
  const dir = args.at(-1)
  for (const source of args.slice(1, -1)) {
    fs.cpSync(source, path.join(dir, path.basename(source)), { recursive: true, verbatimSymlinks: true })
  }
}

test('the update window is built from the running app without its big payload', async () => {
  const root = tmp()
  const app = fakeInstalledApp(root)
  const work = path.join(root, 'work')
  fs.mkdirSync(work)
  const calls = []
  const bundle = path.join(work, 'Updater.app')
  await buildHelperBundle({
    appBundle: app,
    dest: bundle,
    run: async (command, args) => {
      calls.push(command)
      if (command === 'cp') fakeCp(args)
      return {}
    },
  })
  const has = (rel) => fs.existsSync(path.join(bundle, rel))
  for (const keep of [
    'Contents/Info.plist', 'Contents/PkgInfo', 'Contents/MacOS/SurgicalAI',
    'Contents/Frameworks/Electron Framework.framework/Electron Framework', 'Contents/_CodeSignature/CodeResources',
    'Contents/Resources/icon.icns', 'Contents/Resources/app/src/main.mjs', 'Contents/Resources/de.lproj',
  ]) assert.ok(has(keep), `missing ${keep}`)
  for (const big of HELPER_SKIP_RESOURCES) assert.equal(has(`Contents/Resources/${big}`), false, `${big} should stay behind`)
  // Two bulk copies and a quarantine strip: not one process per file.
  assert.deepEqual(calls, ['cp', 'cp', 'xattr'])
  fs.rmSync(root, { recursive: true, force: true })
})

test('cloning falls back to a plain copy when the volume cannot clone', async () => {
  const root = tmp()
  const app = fakeInstalledApp(root)
  const bundle = path.join(root, 'Updater.app')
  const flags = []
  await buildHelperBundle({
    appBundle: app,
    dest: bundle,
    run: async (command, args) => {
      if (command === 'cp') {
        flags.push(args[0])
        if (args[0] === '-cRp') throw new Error('Operation not supported')
        fakeCp(args)
      }
      return {}
    },
  })
  assert.deepEqual(flags, ['-cRp', '-Rp', '-cRp', '-Rp'])
  assert.ok(fs.existsSync(path.join(bundle, 'Contents/MacOS/SurgicalAI')))
  fs.rmSync(root, { recursive: true, force: true })
})

test('the update window copy is scrubbed of quarantine and the original is left alone', { skip: process.platform !== 'darwin' }, async () => {
  const run = promisify(execFileCb)
  const root = tmp()
  const app = fakeInstalledApp(root)
  const flag = '0083;66b8e0a0;Safari;00000000-0000-0000-0000-000000000000'
  await run('xattr', ['-w', '-r', 'com.apple.quarantine', flag, app])
  const carries = async (target) => {
    try {
      await run('xattr', ['-p', 'com.apple.quarantine', target])
      return true
    } catch {
      return false
    }
  }
  assert.equal(await carries(app), true)
  const bundle = path.join(root, 'Updater.app')
  await buildHelperBundle({ appBundle: app, dest: bundle }) // the real cp -c and xattr
  for (const rel of ['', 'Contents/MacOS/SurgicalAI', 'Contents/Resources/app/src/main.mjs']) {
    assert.equal(await carries(path.join(bundle, rel)), false, `copy still quarantined: ${rel}`)
    assert.equal(await carries(path.join(app, rel)), true, `original changed: ${rel}`)
  }
  assert.ok(fs.statSync(path.join(bundle, 'Contents/MacOS/SurgicalAI')).mode & 0o111) // still executable
  fs.rmSync(root, { recursive: true, force: true })
})

test('starting the update window launches the private copy with its own command line', async () => {
  const root = tmp()
  const app = fakeInstalledApp(root)
  const work = path.join(root, 'work')
  fs.mkdirSync(work)
  const progressFile = path.join(work, 'progress.json')
  const spawned = []
  const child = new EventEmitter()
  child.pid = 4321
  child.unref = () => {}
  const helper = await startUpdaterHelper({
    work,
    progressFile,
    stateDir: '/Users/me/state',
    version: '0.1.116',
    position: { x: 100, y: 50 },
    appBundle: app,
    execName: 'SurgicalAI',
    run: async (command, args) => {
      if (command === 'cp') fakeCp(args)
      return {}
    },
    spawnImpl: (exe, args, options) => {
      spawned.push({ exe, args, options })
      return child
    },
    env: { ELECTRON_RUN_AS_NODE: '1', KEEP_ME: 'yes' },
    log: quiet,
  })
  assert.equal(helper.pid, 4321)
  assert.equal(spawned[0].exe, path.join(work, 'Updater.app/Contents/MacOS/SurgicalAI'))
  assert.equal(spawned[0].args[0], HELPER_FLAG)
  assert.ok(spawned[0].args.includes(`--sai-progress=${progressFile}`))
  assert.ok(spawned[0].args.includes('--sai-pos=100,50'))
  assert.equal(spawned[0].options.detached, true) // it must outlive the app
  assert.equal(spawned[0].options.stdio, 'ignore')
  assert.equal(spawned[0].options.env.KEEP_ME, 'yes')
  assert.equal('ELECTRON_RUN_AS_NODE' in spawned[0].options.env, false)
  // A launch error later on must not become an uncaught exception in the app.
  assert.doesNotThrow(() => child.emit('error', new Error('spawn EACCES')))
  fs.rmSync(root, { recursive: true, force: true })
})

test('without a packaged app, or if the copy fails, there is simply no update window', async () => {
  const logs = []
  const base = { work: tmp(), progressFile: '/tmp/x/progress.json', stateDir: '', version: '', position: null, spawnImpl: () => { throw new Error('unreachable') }, log: (line) => logs.push(line) }
  assert.equal(await startUpdaterHelper({ ...base, appBundle: '', execName: 'SurgicalAI', run: async () => ({}) }), null)
  const root = tmp()
  const app = fakeInstalledApp(root)
  assert.equal(await startUpdaterHelper({
    ...base, appBundle: app, execName: 'SurgicalAI', run: async () => { throw new Error('disk full') },
  }), null)
  assert.match(logs.join('\n'), /updater window unavailable: disk full/)
  fs.rmSync(root, { recursive: true, force: true })
  fs.rmSync(base.work, { recursive: true, force: true })
})

test('appBundleOf finds the .app a packaged executable lives in', () => {
  assert.equal(appBundleOf('/Applications/SurgicalAI.app/Contents/MacOS/SurgicalAI'), '/Applications/SurgicalAI.app')
  assert.equal(appBundleOf('/usr/local/bin/node'), '')
  assert.equal(appBundleOf(''), '')
})

test('old update leftovers are removed, recent and unrelated folders are not', async () => {
  const root = tmp('sai-prune-')
  const now = Date.now()
  const make = (name, ageMs) => {
    const dir = path.join(root, name)
    fs.mkdirSync(dir)
    fs.writeFileSync(path.join(dir, 'file'), 'x')
    const when = new Date(now - ageMs)
    fs.utimesSync(dir, when, when)
    return dir
  }
  const old = make('surgicalai-update-AbC123', 3 * 3600_000)
  const oldUi = make('surgicalai-updater-ui-xYz789', 2 * 3600_000)
  const fresh = make('surgicalai-update-Fresh1', 60_000)
  const other = make('something-else', 9 * 3600_000)
  const lookalike = make('surgicalai-update-notes', 9 * 3600_000)
  fs.writeFileSync(path.join(root, 'surgicalai-update-file'), 'not a folder')
  assert.equal(await pruneUpdateWork(root, { now, maxAgeMs: 3600_000 }), 2)
  assert.equal(fs.existsSync(old), false)
  assert.equal(fs.existsSync(oldUi), false)
  assert.equal(fs.existsSync(fresh), true)
  assert.equal(fs.existsSync(other), true)
  assert.equal(fs.existsSync(lookalike), true) // only names mkdtemp could have made
  assert.equal(fs.existsSync(path.join(root, 'surgicalai-update-file')), true)
  assert.equal(await pruneUpdateWork(path.join(root, 'missing')), 0)
  fs.rmSync(root, { recursive: true, force: true })
})
