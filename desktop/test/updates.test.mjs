import assert from 'node:assert/strict'
import test from 'node:test'
import { compareVersions, latestMacRelease } from '../src/pure.mjs'

test('compareVersions', () => {
  assert.equal(compareVersions('1.0.0', '1.0.0'), 0)
  assert.equal(compareVersions('1.0.1', '1.0.0'), 1)
  assert.equal(compareVersions('0.9.9', '1.0.0'), -1)
})

test('latestMacRelease ignores stable and v3 tags', () => {
  const releases = [
    { tag_name: 'stable', draft: false, prerelease: false, assets: [], body: '' },
    { tag_name: 'v3.8.0', draft: false, prerelease: false, assets: [], body: '' },
    {
      tag_name: 'mac-v0.2.0',
      draft: false,
      prerelease: false,
      html_url: 'https://example.com/r',
      body: 'notes',
      assets: [{ name: 'SurgicalAI-0.2.0-arm64.dmg', browser_download_url: 'https://example.com/x.dmg' }],
    },
  ]
  assert.deepEqual(latestMacRelease(releases, '0.1.0'), {
    version: '0.2.0',
    url: 'https://example.com/x.dmg',
    notes: 'notes',
    page: 'https://example.com/r',
  })
  assert.equal(latestMacRelease(releases, '0.2.0'), null)
})

test('latestMacRelease skips drafts and prereleases', () => {
  const releases = [{
    tag_name: 'mac-v9.0.0',
    draft: true,
    prerelease: false,
    assets: [{ name: 'SurgicalAI-9.0.0-arm64.dmg', browser_download_url: 'https://x' }],
  }]
  assert.equal(latestMacRelease(releases, '0.0.0'), null)
})

test('missing dmg asset yields null url', () => {
  const releases = [{
    tag_name: 'mac-v1.0.0',
    draft: false,
    prerelease: false,
    html_url: 'https://page',
    body: '',
    assets: [{ name: 'other.zip', browser_download_url: 'https://z' }],
  }]
  const hit = latestMacRelease(releases, '0.0.0')
  assert.equal(hit.version, '1.0.0')
  assert.equal(hit.url, null)
  assert.equal(hit.page, 'https://page')
})

test('latestMacRelease honors skipVersions', () => {
  const releases = [{
    tag_name: 'mac-v0.3.0',
    draft: false,
    prerelease: false,
    body: '',
    assets: [{ name: 'SurgicalAI-0.3.0-arm64.dmg', browser_download_url: 'https://x' }],
  }]
  assert.equal(latestMacRelease(releases, '0.1.0', { skipVersions: ['0.3.0'] }), null)
  assert.equal(latestMacRelease(releases, '0.1.0', { skipVersions: [] }).version, '0.3.0')
})