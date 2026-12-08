import assert from 'node:assert/strict'
import test from 'node:test'
import {
  INSTALL_DEST,
  assertDownloadUrl,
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
  })
  assert.match(script, /\/Applications\/SurgicalAI\.app/)
  assert.match(script, /xattr -dr com\.apple\.quarantine/)
  assert.match(script, /^open /m)
  assert.throws(() => swapScript({ pid: '42; rm -rf /', dest: INSTALL_DEST, src: '/tmp/SurgicalAI.app' }))
  assert.throws(() => swapScript({ pid: 1, dest: '/tmp/SurgicalAI.app', src: '/tmp/SurgicalAI.app' }))
})
