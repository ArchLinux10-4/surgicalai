/** Dev-only visual fixture. Call `window.__buildReplay(sessionId, scenario)` in the console. */
import { tapStreamStart, type TapHandle } from '../streamTap.ts'

declare global {
  interface Window {
    __buildReplay?: (sessionId: string, scenario?: string) => void
  }
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

async function send(tap: TapHandle, chunk: Record<string, unknown>, delay = 40) {
  tap.chunk(chunk)
  if (delay) await sleep(delay)
}

const STEPS = [
  ['src/publicSite/freeSearch/paid/FreeSearchReport.jsx', 'FreeSearchReport'],
  ['src/publicSite/freeSearch/paid/FreeSearchReport.jsx', 'export'],
  ['src/publicSite/freeSearch/paid/BriefExportMenu.jsx', 'disabled'],
  ['src/publicSite/freeSearch/paid/BriefExportMenu.jsx', 'onExported'],
  ['src/publicSite/freeSearch/paid/FreeSearchDemo.jsx', 'imports'],
  ['src/publicSite/freeSearch/paid/FreeSearchDemo.jsx', 'api'],
  ['src/publicSite/freeSearch/paid/report.css', 'theme'],
  ['src/publicSite/freeSearch/paid/notes.md', 'copy'],
  ['src/publicSite/freeSearch/paid/index.js', 'route'],
].map(([filename, symbol], id) => ({ id, filename, symbol, merged: 1 }))

function hunk(oldStart: number, rows: Array<[string, string]>) {
  let oldLine = oldStart
  let newLine = oldStart
  const built = rows.map(([kind, text]) => {
    if (kind === 'del') {
      const row = { t: 'del', o: oldLine, n: null, x: text }
      oldLine += 1
      return row
    }
    if (kind === 'add') {
      const row = { t: 'add', o: null, n: newLine, x: text }
      newLine += 1
      return row
    }
    const row = { t: 'ctx', o: oldLine, n: newLine, x: text }
    oldLine += 1
    newLine += 1
    return row
  })
  const added = built.filter((row) => row.t === 'add').length
  const removed = built.filter((row) => row.t === 'del').length
  return { hunk: { old_start: oldStart, new_start: oldStart, rows: built }, added, removed }
}

async function editMulti(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'smart', mode: 'edit', message: 'Free search: return tracking and $25 paid reports' })
  await send(tap, { type: 'build_steps', steps: STEPS })
  for (let i = 0; i < 3; i++) await send(tap, { type: 'build_step', id: i, status: 'done', kind: 'edit' }, 20)
  await send(tap, { type: 'build_step', id: 3, status: 'running', kind: 'edit' })
  const cards = [
    ['FreeSearchReport.jsx', 'FreeSearchReport', 0, hunk(62, [
      ['ctx', ' */'],
      ['del', 'export default function FreeSearchReport({ report }) {'],
      ['add', 'export default function FreeSearchReport({ report, onExported }) {'],
      ['ctx', '  const { t } = useDashboardTheme();'],
    ])],
    ['FreeSearchReport.jsx', 'FreeSearchReport', 1, hunk(167, [
      ['ctx', '            getStyledSnapshot={getStyledSnapshot}'],
      ['add', '            onExported={onDownloaded}'],
      ['ctx', '          />'],
    ])],
    ['BriefExportMenu.jsx', 'BriefExportMenu', 2, hunk(41, [
      ['ctx', '  disabled = false,'],
      ['add', '  onExported,'],
      ['ctx', '}) {'],
    ])],
    ['BriefExportMenu.jsx', 'BriefExportMenu', 3, hunk(100, [
      ['ctx', '    if (result?.warnings?.length) setNotice(result.warnings[0]);'],
      ['add', '    try { onExported?.(format); } catch { /* ignore */ }'],
      ['ctx', '  } catch (err) {'],
    ])],
    ['FreeSearchDemo.jsx', 'imports', 4, hunk(2, [
      ['ctx', "import FreeSearchPage from '../FreeSearchPage.jsx';"],
      ['del', "import { createMockApi } from '../api/mockApi.js';"],
      ['add', "import { withPaidMock } from '../withPaidMock.js';"],
      ['ctx', "import DemoControls from './DemoControls.jsx';"],
    ])],
    ['FreeSearchDemo.jsx', 'api', 5, hunk(20, [
      ['ctx', '  flagsRef.current = flags;'],
      ['del', '  const api = useMemo(() => createMockApi(), []);'],
      ['add', '  const api = useMemo(() => withPaidMock(), []);'],
      ['ctx', ''],
    ])],
  ] as const
  for (const [filename, symbol, step, diff] of cards) {
    await send(tap, {
      type: 'build_edit',
      id: `b${step}`,
      step,
      filename,
      symbol,
      kind: 'edit',
      added: diff.added,
      removed: diff.removed,
      truncated: false,
      hunks: [diff.hunk],
    }, 80)
  }
  await send(tap, { type: 'thinking_start' })
  await send(tap, { type: 'thinking', content: 'Checking the paid-report export path.' }, 0)
}

async function editLive(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'smart', mode: 'edit', message: 'Rename the save button' })
  await send(tap, { type: 'phase', phase: 'code' })
  await send(tap, {
    type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'Button.tsx', symbol: 'Button',
    mode: 'symbol', start_line: 10, original: 'export function Button() {\n  return <button>Save</button>\n}\n',
  })
  const next = 'export function Button() {\n  return <button>Apply</button>\n}\n'
  for (const ch of next) {
    tap.chunk({ type: 'edit_live', op: 'delta', id: 'le_1_1', field: 'new_code', text: ch })
    await sleep(12)
  }
  await send(tap, { type: 'edit_live', op: 'close', id: 'le_1_1', mode: 'symbol' })
}

async function planBuild(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'plan', runId: 'replay' })
  await send(tap, { type: 'plan_updated', title: 'Checkout plan', tasks: [{ filename: 'cart.py', symbol: 'checkout', title: 'Total the cart' }] })
  await send(tap, { type: 'build_steps', steps: [
    { id: 0, filename: 'cart.py', symbol: 'checkout', merged: 2 },
    { id: 1, filename: 'cart.py', symbol: 'tax', merged: 1 },
  ] })
  await send(tap, { type: 'build_step', id: 0, status: 'done', kind: 'edit' })
  await send(tap, { type: 'build_step', id: 1, status: 'running', kind: 'edit' })
  await send(tap, { type: 'progress', content: '⏳ Still editing tax... (15s)' })
  await send(tap, {
    type: 'edit_live', op: 'open', id: 'le_2_0', step: 1, filename: 'cart.py', symbol: 'tax',
    mode: 'snippet', start_line: 12, original: null,
  })
  await send(tap, { type: 'edit_live', op: 'delta', id: 'le_2_0', step: 1, field: 'new_code', text: 'return subtotal * 0.08' })
  await send(tap, { type: 'edit_live', op: 'close', id: 'le_2_0', step: 1, mode: 'snippet' })
  const landed = hunk(12, [
    ['del', 'return 0'],
    ['add', 'return subtotal * 0.08'],
  ])
  await send(tap, {
    type: 'build_edit', id: 'b1', step: 1, filename: 'cart.py', symbol: 'tax', kind: 'edit',
    added: landed.added, removed: landed.removed, truncated: false, hunks: [landed.hunk],
  })
  await send(tap, { type: 'thinking_start' })
}

async function agent(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'smart', mode: 'agent', message: 'Ship the export' })
  await send(tap, { type: 'task_plan', tasks: [
    { id: 'a', title: 'Read the export menu' },
    { id: 'b', title: 'Wire onExported' },
    { id: 'c', title: 'Check the demo' },
  ] })
  tap.end('done')
  const task = tapStreamStart(sessionId, { kind: 'task', taskId: 'b', runId: 'replay' })
  await send(task, { type: 'task_start', id: 'b' })
  await send(task, { type: 'task_progress', content: 'Editing BriefExportMenu' })
  await send(task, { type: 'edit_live', op: 'open', id: 'le_1_1', filename: 'BriefExportMenu.jsx', symbol: 'Menu', mode: 'snippet', start_line: 40, original: null })
  await send(task, { type: 'edit_live', op: 'delta', id: 'le_1_1', field: 'old_code', text: 'disabled = false,' })
  await send(task, { type: 'edit_live', op: 'delta', id: 'le_1_1', field: 'new_code', text: 'disabled = false,\n  onExported,' })
}

async function failed(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'plan', runId: 'replay' })
  await send(tap, { type: 'build_steps', steps: [{ id: 0, filename: 'a.py', symbol: 'run', merged: 1 }] })
  await send(tap, { type: 'build_step', id: 0, status: 'running', kind: 'edit' })
  await send(tap, { type: 'plan_failed', reason: 'The edit did not land in cart.py.' })
  tap.end('done')
}

async function stopped(sessionId: string) {
  const tap = tapStreamStart(sessionId, { kind: 'smart', mode: 'edit', message: 'Stop this build' })
  await send(tap, { type: 'phase', phase: 'code' })
  await send(tap, { type: 'edit_start' })
  tap.end('aborted')
}

const SCENARIOS: Record<string, (sessionId: string) => Promise<void>> = {
  'edit-multi': editMulti,
  'edit-live': editLive,
  'plan-build': planBuild,
  agent,
  failed,
  stopped,
}

export function playBuildReplay(sessionId: string, scenario = 'edit-multi') {
  const play = SCENARIOS[scenario] || SCENARIOS['edit-multi']
  void play(sessionId)
}

window.__buildReplay = playBuildReplay
