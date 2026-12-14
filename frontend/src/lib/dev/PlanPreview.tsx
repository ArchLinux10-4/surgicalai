/** Dev-only fixture at `/?plan=1`. Not part of the logged-in app. */
import { useEffect, useState } from 'react'
import { PlanCard } from '../../components/plan/PlanCard'
import { PlanTab } from '../../components/plan/PlanTab'
import { PlanWorkspace } from '../../components/plan/PlanWorkspace'
import { AgentTimeline } from '../../components/plan/AgentTimeline'
import { PlanQuestionsCard } from '../../components/PlanQuestionsCard'
import { PlanUpdateCard } from '../../components/plan/PlanUpdateNote'
import type { PlanUpdateNote } from '../planUpdateNote'
import { useAppStore } from '../../stores/appStore'
import { useBuildStore } from '../../buildux/buildStore'
import type { TimelineSegment } from '../streamTimeline'
import type { ToolRow } from '../../types'
import type { PlanPhase, PlanTask } from '../../types'
import type { PlanSlice } from '../planSlices'

const PREVIEW_SESSION = 'preview-session'
const PREVIEW_PLAN = 'preview-plan'

function show(phase: PlanPhase, tasks: PlanTask[], markdown = DOC, extra: Partial<PlanSlice> = {}) {
  const slice: PlanSlice = {
    planId: PREVIEW_PLAN,
    sessionId: PREVIEW_SESSION,
    runId: 'preview-run',
    phase,
    tasks,
    markdown,
    title: 'Add dark mode',
    version: 1,
    orphaned: false,
    chatTitle: '',
    missingFiles: [],
    status: null,
    lastUpdate: null,
    lastUpdateAt: null,
    ...extra,
  }
  useAppStore.setState({
    plansBySession: { [PREVIEW_SESSION]: slice },
    planMeta: { [PREVIEW_PLAN]: { sessionId: PREVIEW_SESSION, title: slice.title, orphaned: false } },
    planTabs: { ids: [PREVIEW_PLAN], activeId: PREVIEW_PLAN },
  })
}

if (!document.documentElement.dataset.theme) document.documentElement.dataset.theme = 'dark'

const DOC = `# Add dark mode

Adds a theme store, a header toggle, and persists the user's choice across reloads.

\`\`\`implementation_plan
[]
\`\`\`
`

function task(partial: Partial<PlanTask> & Pick<PlanTask, 'id' | 'status'>): PlanTask {
  return {
    seq: 1,
    title: 'Step',
    detail: '',
    filename: 'file.ts',
    symbol: 'fn',
    ...partial,
  }
}

const UPDATED_NOTE: PlanUpdateNote = {
  kind: 'updated',
  version: 3,
  title: 'Add dark mode',
  verified: true,
  change: {
    previous_version: 2,
    version: 3,
    steps_before: 2,
    steps_after: 3,
    added: [{ label: 'theme.ts · persist', filename: 'theme.ts', symbol: 'persist' }],
    changed: [{ label: 'Header.tsx · Toggle', filename: 'Header.tsx', symbol: 'Toggle', before: 'Add toggle to header', after: 'Add toggle to header, with a tooltip' }],
    removed: [],
    summary: '1 step added, 1 changed',
  },
}

const NOTE_FIXTURES: PlanUpdateNote[] = [
  { kind: 'created', version: 1, title: 'Add dark mode', verified: true, change: { steps_after: 3 } },
  UPDATED_NOTE,
  { kind: 'unchanged', version: 3, title: 'Add dark mode' },
  { kind: 'kept', reason: 'invalid_json', text: "The model's reply had no valid step list, so the saved plan was kept." },
  { kind: 'locked', text: "A build is running, so the plan can't change until it finishes." },
  { kind: 'missing', text: 'The model did not return a plan, so nothing was saved.' },
]

const FIXTURES: Record<string, () => void> = {
  ready: () => show('ready', [
    task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts' }),
    task({ id: '2', status: 'pending', detail: 'Add toggle to header', filename: 'Header.tsx' }),
    task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
  ]),
  reviewing: () => show('ready', [
    task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts' }),
    task({ id: '2', status: 'pending', detail: 'Add toggle to header', filename: 'Header.tsx' }),
  ], DOC, { version: 2, status: { stage: 'reviewing', version: 2 } }),
  updated: () => show('ready', [
    task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts', symbol: 'store' }),
    task({ id: '2', status: 'pending', detail: 'Add toggle to header, with a tooltip', filename: 'Header.tsx', symbol: 'Toggle' }),
    task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts', symbol: 'persist' }),
  ], DOC, { version: 3, lastUpdate: UPDATED_NOTE, lastUpdateAt: Date.now() }),
  building: () => show('implementing', [
    task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 12, removed: 0 }),
    task({ id: '2', status: 'running', detail: 'Add toggle to header', filename: 'Header.tsx' }),
    task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
  ]),
  partial: () => show('blocked', [
    task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 8, removed: 1 }),
    task({ id: '2', status: 'blocked', detail: 'Wire CSS variables', filename: 'app.css', result_summary: 'Could not find `--bg` in app.css' }),
    task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
  ]),
  failed: () => show('ready', [
    task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts', result_summary: 'Build crashed: connection reset' }),
  ]),
  complete: () => show('complete', [
    task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 12, removed: 0 }),
    task({ id: '2', status: 'done', detail: 'Add toggle to header', filename: 'Header.tsx', delivered: true, added: 4, removed: 1 }),
  ]),
}

const QUESTION_FIXTURE = [
  { id: 'q1', question: 'Extend the existing theme or add a new store module?', options: [{ label: 'Extend theme', recommended: true }, { label: 'New module' }] },
  { id: 'q2', question: 'Which persistence API?', options: [{ label: 'localStorage' }, { label: 'session cookie' }] },
  { id: 'q3', question: 'Anything else to consider?', options: [] },
]

const SCENARIOS = ['ready', 'reviewing', 'updated', 'notes', 'building', 'partial', 'failed', 'complete', 'questions'] as const

export default function PlanPreview() {
  const [scenario, setScenario] = useState<(typeof SCENARIOS)[number]>('ready')
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  const [width, setWidth] = useState<'wide' | 'phone'>('wide')
  const [surface, setSurface] = useState<'card' | 'tab' | 'workspace'>('card')

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  useEffect(() => {
    if (scenario === 'questions' || scenario === 'notes') {
      show('idle', [], '')
      return
    }
    FIXTURES[scenario]?.()
  }, [scenario])

  useEffect(() => {
    if (surface !== 'workspace') return
    const t0 = Date.now() - 4000
    const toolSearch: ToolRow = {
      id: 'tool-search', kind: 'search', label: 'Searching the repo', doneLabel: 'Searched the repo',
      target: 'theme store', status: 'done', startedAt: t0, endedAt: t0 + 800, ms: 800,
    }
    const toolCmd: ToolRow = {
      id: 'tool-cmd', kind: 'local', label: 'Running a local command', doneLabel: 'Ran a local command',
      target: 'npm test -- theme', status: 'done', startedAt: t0 + 900, endedAt: t0 + 2100, ms: 1200,
      summary: '1 passed', preview: 'ok theme.test.ts',
    }
    const timeline: TimelineSegment[] = [
      { kind: 'thinking', id: 'th', text: 'Check the existing theme store before adding a toggle.', startedAt: t0, endedAt: t0 + 1400 },
      { kind: 'tool', id: 'tool-search', at: 3 },
      { kind: 'tool', id: 'tool-cmd', at: 4 },
      { kind: 'build_card', id: 'preview-edit', at: 5 },
      { kind: 'text', id: 'tx', from: 0, at: 6 },
    ]
    useAppStore.setState({
      activeSessions: PREVIEW_SESSION,
      isStreaming: true,
      streamingMessage: 'The header toggle writes the saved theme.',
      sessionTimeline: { [PREVIEW_SESSION]: timeline },
      toolActivity: { [PREVIEW_SESSION]: { startedAt: t0, rows: [toolSearch, toolCmd] } },
    })
    useBuildStore.setState({
      runs: {
        [PREVIEW_SESSION]: {
          sessionId: PREVIEW_SESSION,
          kind: 'plan',
          title: 'Add dark mode',
          status: 'working',
          visible: true,
          startedAt: t0,
          endedAt: null,
          steps: [],
          cards: [{
            id: 'preview-edit',
            streamSeq: 1,
            stepId: null,
            planStep: null,
            filename: 'Header.tsx',
            symbol: 'ThemeToggle',
            kind: 'edit',
            status: 'done',
            hunks: [{ oldStart: 1, newStart: 1, rows: [
              { t: 'del', o: 1, n: null, x: 'const theme = "light"' },
              { t: 'add', o: null, n: 1, x: 'const theme = stored ?? "dark"' },
            ] }],
            added: 4,
            removed: 1,
            truncated: false,
          }],
          detail: '',
          thinking: false,
          error: '',
          serverRun: false,
          settledStreams: [],
          openStreams: [],
          accepted: [],
          hasTaskPlan: false,
          hasBuildSteps: true,
          phase: null,
          planTitles: {},
          streamTask: {},
          added: 4,
          removed: 1,
          files: ['Header.tsx'],
        },
      },
    })
  }, [surface])

  return (
    <div className="min-h-screen bg-base text-ink">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2 text-[12px]">
        {SCENARIOS.map((name) => (
          <button
            key={name}
            type="button"
            className={`rounded-md border px-2 py-1 ${scenario === name ? 'border-accent text-ink' : 'border-border text-muted'}`}
            onClick={() => setScenario(name)}
          >
            {name}
          </button>
        ))}
        <button type="button" className="rounded-md border border-border px-2 py-1 text-muted" onClick={() => setTheme((v) => (v === 'dark' ? 'light' : 'dark'))}>
          {theme}
        </button>
        <button type="button" className="rounded-md border border-border px-2 py-1 text-muted" onClick={() => setWidth((v) => (v === 'wide' ? 'phone' : 'wide'))}>
          {width === 'wide' ? '1280' : '390'}
        </button>
        <button
          type="button"
          className={`rounded-md border px-2 py-1 ${surface === 'tab' ? 'border-accent text-ink' : 'border-border text-muted'}`}
          onClick={() => setSurface((v) => (v === 'card' ? 'tab' : v === 'tab' ? 'workspace' : 'card'))}
        >
          {surface === 'card' ? 'PlanCard' : surface === 'tab' ? 'Plan tab' : 'Workspace'}
        </button>
      </div>
      <div className={`mx-auto flex h-[calc(100vh-42px)] flex-col overflow-hidden border-x border-border ${width === 'phone' ? 'w-[390px]' : 'w-full max-w-[1280px]'}`}>
        {scenario === 'notes' ? (
          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-4">
            {NOTE_FIXTURES.map((n) => <PlanUpdateCard key={n.kind} note={n} onOpen={() => {}} />)}
          </div>
        ) : scenario === 'questions' ? (
          <div className="min-h-0 flex-1 overflow-y-auto py-4">
            <PlanQuestionsCard questions={QUESTION_FIXTURE} onSubmit={() => {}} />
          </div>
        ) : surface === 'workspace' ? (
          <PlanWorkspace planId="preview-plan">
            <div className="min-h-0 flex-1 overflow-y-auto">
              <AgentTimeline sessionId={PREVIEW_SESSION} content="The header toggle writes the saved theme." />
            </div>
          </PlanWorkspace>
        ) : (
          <div className="min-h-0 flex-1 overflow-y-auto py-4">
            {surface === 'tab' ? <PlanTab planId="preview-plan" /> : <PlanCard sessionId="preview-session" />}
          </div>
        )}
      </div>
    </div>
  )
}