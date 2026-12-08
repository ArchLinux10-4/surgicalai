import assert from 'node:assert/strict'
import test from 'node:test'
import { readFile, rm } from 'node:fs/promises'
import { dirname } from 'node:path'
import {
  INSTALL_DEST,
  assertDownloadUrl,
  installMacUpdate,
  mountPointFromHdiutil,
  swapScript,
} from '../src/macUpdateInstall.mjs'

test('accepts only this repo arm64 dmg', () => {
  assert.doesNotThrow(() => assertDownloadUrl(
    'https://github.com/ArchLinux10-4/surgicalai/releases/download/mac-v0.1.5/SurgicalAI-0.1.5-arm64.dmg',
  ))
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

test('swapScript installs only Applications and clears quarantine', () => {
  const script = swapScript({
    pid: 42,
    dest: INSTALL_DEST,
    src: '/tmp/surgicalai-update-x/SurgicalAI.app',
    stateDir: '/tmp/surgicalai-state',
    to: '0.1.21',
  })
  assert.match(script, /\/Applications\/SurgicalAI\.app/)
  assert.match(script, /xattr -dr com\.apple\.quarantine/)
  assert.match(script, /^open /m)
  assert.throws(() => swapScript({
    pid: '42; rm -rf /',
    dest: INSTALL_DEST,
    src: '/tmp/SurgicalAI.app',
    stateDir: '/tmp/s',
    to: '1.0.0',
  }))
  assert.throws(() => swapScript({
    pid: 1,
    dest: '/tmp/SurgicalAI.app',
    src: '/tmp/SurgicalAI.app',
    stateDir: '/tmp/s',
    to: '1.0.0',
  }))
})

test('update status switches to installing only after the download is written', async (t) => {
  const stages = []
  const url = 'https://github.com/ArchLinux10-4/surgicalai/releases/download/mac-v0.1.5/SurgicalAI-0.1.5-arm64.dmg'
  await installMacUpdate({ url, onStatus: (stage) => stages.push(stage), quit: () => stages.push('quit') }, {
    fetchImpl: async () => {
      assert.deepEqual(stages, ['downloading'])
      return new Response('mock dmg')
    },
    execFile: async (command, args) => {
      if (command === 'hdiutil' && args[0] === 'attach') {
        const dmg = args.at(-1)
        t.after(() => rm(dirname(dmg), { recursive: true, force: true }))
        assert.equal(await readFile(dmg, 'utf8'), 'mock dmg')
        assert.deepEqual(stages, ['downloading', 'installing'])
        return { stdout: '/dev/disk9 /Volumes/SurgicalAI' }
      }
      if (command === 'find') return { stdout: '/Volumes/SurgicalAI/SurgicalAI.app' }
      return {}
    },
    spawn: () => ({ unref() {} }),
  })
  assert.deepEqual(stages, ['downloading', 'installing', 'quit'])
})
