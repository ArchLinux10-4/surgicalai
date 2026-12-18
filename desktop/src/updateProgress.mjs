/**
 * Update progress protocol, shared by the app, the swap script and the update
 * window. Pure fs and data: no electron, so node can test all of it.
 *
 * One small JSON file says where an update is. Whoever is doing the work (the
 * app while it downloads, the swap script once the app has quit) rewrites it
 * atomically. The update window only ever reads it, so it can never break an
 * install: if it dies, the update carries on without it.
 */
import fs from 'node:fs'
import path from 'node:path'

export const HELPER_FLAG = '--sai-updater-helper'
export const PROGRESS_FILE = 'progress.json'
export const HELPER_READY_FILE = 'helper-ready.json'
export const PROTOCOL = 1

/** The steps the user sees, in order. The index is the `step` of a view. */
export const STEPS = Object.freeze([
  Object.freeze({ id: 'download', label: 'Download' }),
  Object.freeze({ id: 'prepare', label: 'Prepare' }),
  Object.freeze({ id: 'close', label: 'Close app' }),
  Object.freeze({ id: 'install', label: 'Install' }),
  Object.freeze({ id: 'restart', label: 'Restart' }),
])

const ACTIVE = {
  downloading: {
    step: 0,
    title: 'Downloading update',
    detail: 'Installation starts when the download finishes.',
  },
  preparing: {
    step: 1,
    title: 'Preparing update',
    detail: 'Unpacking the new version. SurgicalAI keeps running until this is done.',
  },
  closing: {
    step: 2,
    title: 'Closing SurgicalAI',
    detail: 'Waiting for the app to shut down safely.',
  },
  installing: {
    step: 3,
    title: 'Installing update',
    detail: 'Replacing the old version with the new one.',
  },
  restarting: {
    step: 4,
    title: 'Restarting SurgicalAI',
    detail: 'Opening the updated app.',
  },
  starting: {
    step: 4,
    title: 'Starting SurgicalAI',
    detail: 'The new version is starting up. Its window will appear in a moment.',
  },
}

const FINAL = {
  done: { tone: 'ok', title: 'Update complete', detail: 'SurgicalAI is ready.' },
  'rolled-back': {
    tone: 'error',
    title: 'The update was undone',
    detail: 'The new version did not start, so your previous version was restored.',
  },
  failed: {
    tone: 'error',
    title: 'The update did not finish',
    detail: 'Your previous version was kept. Open SurgicalAI from Applications to continue.',
  },
  // The app stopped the install itself (for example a failed download) and
  // shows its own message, so the window just goes away.
  cancelled: { tone: 'ok', title: '', detail: '' },
}

const FAIL_REASONS = {
  'missing-update': 'The downloaded update could not be found after SurgicalAI closed.',
  backup: 'The current version could not be backed up, so nothing was changed.',
  install: 'SurgicalAI could not be replaced in Applications. Your previous version was restored.',
  stalled: 'The updater stopped unexpectedly. If SurgicalAI does not open, open it from Applications.',
}

export const ACTIVE_PHASES = Object.freeze(Object.keys(ACTIVE))
export const FINAL_PHASES = Object.freeze(Object.keys(FINAL))
export const isActivePhase = (phase) => Object.hasOwn(ACTIVE, phase)
export const isFinalPhase = (phase) => Object.hasOwn(FINAL, phase)

/** How long a step can sit unchanged before the window says it is still working. */
export const SLOW_AFTER_MS = 20_000

function clampPercent(value) {
  const n = Number(value)
  if (value == null || !Number.isFinite(n)) return null
  return Math.max(0, Math.min(100, Math.round(n)))
}

function wholeNumber(value) {
  const n = Number(value)
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null
}

export function formatBytes(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n < 0) return ''
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`
  if (n >= 1e7) return `${Math.round(n / 1e6)} MB`
  if (n >= 1e5) return `${(n / 1e6).toFixed(1)} MB`
  return `${Math.max(1, Math.round(n / 1e3))} KB`
}

/** Write progress atomically. Progress is advisory, so this never throws. */
export function writeProgress(file, state) {
  if (!file) return false
  try {
    const body = JSON.stringify({ v: PROTOCOL, at: Date.now(), ...state })
    const tmp = `${file}.${process.pid}.tmp`
    fs.writeFileSync(tmp, body, 'utf8')
    fs.renameSync(tmp, file)
    return true
  } catch {
    return false
  }
}

/** Read and sanitise progress. Anything unexpected reads as "nothing yet". */
export function readProgress(file) {
  let raw
  try {
    raw = JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return null
  }
  if (!raw || typeof raw !== 'object' || raw.v !== PROTOCOL) return null
  if (!isActivePhase(raw.phase) && !isFinalPhase(raw.phase)) return null
  return {
    phase: raw.phase,
    percent: clampPercent(raw.percent),
    received: wholeNumber(raw.received),
    total: wholeNumber(raw.total),
    to: /^\d+\.\d+\.\d+$/.test(String(raw.to || '')) ? raw.to : '',
    reason: /^[a-z-]{1,24}$/.test(String(raw.reason || '')) ? raw.reason : '',
    pid: Number.isInteger(raw.pid) && raw.pid > 0 ? raw.pid : 0,
    at: wholeNumber(raw.at) ?? 0,
  }
}

/**
 * What the window shows for a progress state. Every string comes from the
 * fixed tables above plus numbers we format ourselves, so nothing the install
 * scripts write can reach the page as markup.
 */
export function viewFor(state, { stalledMs = 0, lastStep = 0 } = {}) {
  const s = state || { phase: 'preparing', percent: null }
  const to = /^\d+\.\d+\.\d+$/.test(String(s.to || '')) ? s.to : ''
  const subtitle = to ? `Updating to version ${to}` : 'Software update'
  if (isFinalPhase(s.phase)) {
    const final = FINAL[s.phase]
    const detail = s.phase === 'failed' && Object.hasOwn(FAIL_REASONS, s.reason)
      ? FAIL_REASONS[s.reason]
      : final.detail
    const ok = final.tone === 'ok'
    return Object.freeze({
      phase: s.phase,
      tone: final.tone,
      title: final.title,
      detail,
      percent: ok ? 100 : null,
      step: ok ? STEPS.length : Math.min(Math.max(0, lastStep), STEPS.length - 1),
      subtitle,
      hint: '',
      final: true,
      actions: final.tone === 'error',
    })
  }
  const known = isActivePhase(s.phase)
  const active = known ? ACTIVE[s.phase] : ACTIVE.preparing
  const percent = clampPercent(s.percent)
  let detail = active.detail
  if (s.phase === 'downloading' && s.total && s.received != null) {
    detail = `${formatBytes(s.received)} of ${formatBytes(s.total)}`
  }
  return Object.freeze({
    phase: known ? s.phase : 'preparing',
    tone: 'work',
    title: active.title,
    detail,
    percent,
    step: active.step,
    subtitle,
    hint: stalledMs >= SLOW_AFTER_MS ? 'Still working. This can take longer on some Macs.' : '',
    final: false,
    actions: false,
  })
}

/** The step index a phase belongs to, for remembering where an error happened. */
export function stepOf(phase) {
  return isActivePhase(phase) ? ACTIVE[phase].step : null
}

/** JavaScript the main process runs inside the page (CSP forbids page scripts). */
export function renderScript(view) {
  return `(() => {
    const v = ${JSON.stringify(view)};
    const $ = (id) => document.getElementById(id);
    document.body.dataset.tone = v.tone;
    document.body.dataset.phase = v.phase;
    $('subtitle').textContent = v.subtitle;
    $('stage-title').textContent = v.title;
    $('stage-detail').textContent = v.detail;
    const bar = $('bar');
    if (v.percent == null) {
      bar.removeAttribute('aria-valuenow');
      bar.dataset.mode = 'indeterminate';
      $('fill').style.width = '';
      $('pct').textContent = '';
    } else {
      bar.setAttribute('aria-valuenow', String(v.percent));
      bar.dataset.mode = 'determinate';
      $('fill').style.width = v.percent + '%';
      $('pct').textContent = v.percent + '%';
    }
    $('hint').textContent = v.hint;
    document.querySelectorAll('#steps li').forEach((li, i) => {
      const state = v.tone === 'error' && i === v.step ? 'error'
        : i < v.step ? 'done' : i === v.step ? 'current' : 'todo';
      li.dataset.state = state;
      if (state === 'current') li.setAttribute('aria-current', 'step');
      else li.removeAttribute('aria-current');
      li.querySelector('.dot').textContent = state === 'done' ? '\\u2713' : state === 'error' ? '!' : String(i + 1);
    });
    $('actions').hidden = !v.actions;
  })()`
}

/** Command line for the update window: a second, private launch of the app. */
export function helperArgs({ progressFile, stateDir = '', version = '', position = null }) {
  const args = [HELPER_FLAG, `--sai-progress=${progressFile}`]
  if (stateDir) args.push(`--sai-state=${stateDir}`)
  if (version) args.push(`--sai-to=${version}`)
  if (position && Number.isFinite(position.x) && Number.isFinite(position.y)) {
    args.push(`--sai-pos=${Math.round(position.x)},${Math.round(position.y)}`)
  }
  return args
}

/** Parse the helper's command line. Null means this is an ordinary launch. */
export function parseHelperArgs(argv) {
  if (!Array.isArray(argv) || !argv.includes(HELPER_FLAG)) return null
  const get = (name) => {
    const hit = argv.find((a) => typeof a === 'string' && a.startsWith(`--sai-${name}=`))
    return hit ? hit.slice(`--sai-${name}=`.length) : ''
  }
  const progressFile = get('progress')
  if (!progressFile || !path.isAbsolute(progressFile)) return null
  const stateDir = get('state')
  const to = get('to')
  const pos = /^(-?\d{1,5}),(-?\d{1,5})$/.exec(get('pos'))
  return {
    progressFile,
    stateDir: stateDir && path.isAbsolute(stateDir) ? stateDir : '',
    version: /^\d+\.\d+\.\d+$/.test(to) ? to : '',
    position: pos ? { x: Number(pos[1]), y: Number(pos[2]) } : null,
  }
}

export const helperReadyPath = (progressFile) => path.join(path.dirname(progressFile), HELPER_READY_FILE)

/** Resolves true once the update window says it is on screen, false on timeout. */
export async function waitForHelperReady(progressFile, {
  timeoutMs = 8000,
  intervalMs = 100,
  exists = (file) => fs.existsSync(file),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
} = {}) {
  const file = helperReadyPath(progressFile)
  for (let waited = 0; waited <= timeoutMs; waited += intervalMs) {
    if (exists(file)) return true
    await sleep(intervalMs)
  }
  return false
}
