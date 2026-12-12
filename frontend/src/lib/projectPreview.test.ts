import assert from 'node:assert/strict'
import test from 'node:test'
import {
  buttonLabel,
  chipModel,
  chipPollDelayMs,
  coalesceReload,
  commandLine,
  diskNotice,
  isEmphasized,
  mergeStartResult,
  pollDelayMs,
  reloadDelayMs,
  restartCopy,
  shouldOfferProjectPreview,
  statusLine,
  unsavedCopy,
  uptimeLabel,
  type ProjectPreviewStatus,
} from './projectPreview.ts'

function status(partial: Partial<ProjectPreviewStatus>): ProjectPreviewStatus {
  return {
    available: true,
    reason: null,
    message: '',
    state: 'idle',
    need_confirm: false,
    install_command: null,
    dev_command: 'npm run dev',
    project_dir: 'frontend',
    package_manager: 'npm',
    disk_state: 'applied',
    url: null,
    process_id: null,
    started_at: null,
    auto_apply: false,
    unsaved_total: 0,
    unsaved_files: [],
    restart_hint: null,
    log_tail: '',
    ...partial,
  }
}

test('shouldOfferProjectPreview stays off for hosted, mobile, html, and files not in a folder', () => {
  const ok = { hosted: false, mobile: false, isHtml: false, sessionId: 's', fileId: 'f', repoPath: 'src/App.tsx' }
  assert.equal(shouldOfferProjectPreview(ok), true)
  assert.equal(shouldOfferProjectPreview({ ...ok, hosted: true }), false)
  assert.equal(shouldOfferProjectPreview({ ...ok, mobile: true }), false)
  assert.equal(shouldOfferProjectPreview({ ...ok, isHtml: true }), false)
  assert.equal(shouldOfferProjectPreview({ ...ok, repoPath: '' }), false)
  assert.equal(shouldOfferProjectPreview({ ...ok, fileId: null }), false)
  assert.equal(shouldOfferProjectPreview({ ...ok, sessionId: '' }), false)
})

test('isEmphasized when the bundle or sandpack failed', () => {
  assert.equal(isEmphasized({}), false)
  assert.equal(isEmphasized({ unresolvedCount: 2 }), true)
  assert.equal(isEmphasized({ sandpackError: 'boom' }), true)
  assert.equal(isEmphasized({ bundlerError: 'missing react' }), true)
})

test('poll delays', () => {
  assert.equal(pollDelayMs('installing'), 2000)
  assert.equal(pollDelayMs('starting'), 2000)
  assert.equal(pollDelayMs('running'), null)
  assert.equal(pollDelayMs('idle'), null)
  assert.equal(chipPollDelayMs('running'), 5000)
  assert.equal(chipPollDelayMs('failed'), null)
})

test('disk notice, labels, and status line', () => {
  assert.match(diskNotice('pending', false) || '', /unsaved changes/)
  assert.match(diskNotice('applied', true) || '', /unsaved changes/)
  assert.equal(diskNotice('applied', false), null)
  assert.match(diskNotice('conflict', false) || '', /changed on disk/)
  assert.match(diskNotice('missing', false) || '', /missing/)
  assert.equal(buttonLabel('idle'), 'Run dev server')
  assert.equal(buttonLabel('running'), 'Open in Browser')
  assert.equal(commandLine(status({})), 'npm run dev in frontend/')
  assert.equal(statusLine(status({ state: 'running', url: 'http://localhost:5173/' })), 'Running at http://localhost:5173/')
  assert.equal(statusLine(status({ available: false, message: 'Turn on Agent processes in Settings.', state: 'idle' })), 'Turn on Agent processes in Settings.')
})

test('mergeStartResult keeps a running server when a later result is empty', () => {
  const running = status({ state: 'running', url: 'http://localhost:5173/' })
  const idle = status({ state: 'idle', url: null })
  assert.equal(mergeStartResult(running, null), running)
  assert.equal(mergeStartResult(null, idle), idle)
  assert.equal(mergeStartResult(running, idle)?.state, 'running')
  const failed = status({ state: 'failed', reason: 'dev_exited', message: 'The dev server exited.' })
  assert.equal(mergeStartResult(running, failed)?.state, 'failed')
})

test('unsaved copy, restart copy, and uptime', () => {
  assert.equal(unsavedCopy(0, false), null)
  assert.equal(unsavedCopy(0, true), 'Auto-apply on')
  assert.equal(unsavedCopy(1, false), '1 edit is not saved to your folder.')
  assert.equal(unsavedCopy(2, false), '2 edits are not saved to your folder.')
  assert.match(restartCopy('deps') || '', /Reinstall and restart/)
  assert.match(restartCopy('config') || '', /Restart if the preview looks wrong/)
  assert.equal(restartCopy(null), null)
  assert.equal(uptimeLabel(100, 125), '25s')
  assert.equal(uptimeLabel(100, 160), '1m')
  assert.equal(uptimeLabel(null, 100), '')
})

test('chipModel is hidden until a job exists and lists warnings', () => {
  assert.equal(chipModel(null).visible, false)
  assert.equal(chipModel(status({ state: 'idle' })).visible, false)
  const running = chipModel(status({
    state: 'running',
    url: 'http://localhost:5173/',
    started_at: 1_000,
    unsaved_total: 1,
    restart_hint: 'deps',
  }), 1_030)
  assert.equal(running.visible, true)
  assert.equal(running.label, 'Dev server')
  assert.equal(running.sublabel, 'localhost:5173 · 30s')
  assert.equal(running.tone, 'warn')
  assert.ok(running.warnings.some((item) => item.action === 'save'))
  assert.ok(running.warnings.some((item) => item.action === 'reinstall'))
  assert.match(running.lifetime, /quit SurgicalAI/)
  const installing = chipModel(status({ state: 'installing' }))
  assert.equal(installing.label, 'Installing...')
  assert.equal(installing.tone, 'busy')
  const failed = chipModel(status({ state: 'failed', message: 'Dependency install failed.', log_tail: 'npm ERR' }))
  assert.equal(failed.tone, 'fail')
  assert.match(failed.warnings[0]?.text || '', /install failed/)
})

test('reloadDelayMs waits only when the browser is on the preview origin', () => {
  assert.equal(reloadDelayMs('http://localhost:5173/app', 'http://localhost:5173/'), 400)
  assert.equal(reloadDelayMs('http://127.0.0.1:5173/', 'http://localhost:5173/'), 0)
  assert.equal(reloadDelayMs('https://example.com/', 'http://localhost:5173/'), 0)
  assert.equal(reloadDelayMs('', 'http://localhost:5173/'), 0)
  assert.equal(reloadDelayMs('not a url', 'http://localhost:5173/'), 0)
  assert.deepEqual(coalesceReload(false, 400), { fire: true, delayMs: 400 })
  assert.deepEqual(coalesceReload(true, 400), { fire: false, delayMs: 400 })
  assert.deepEqual(coalesceReload(false, 0), { fire: true, delayMs: 0 })
})
