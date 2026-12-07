/** Dev-only fixture at `/?plan=1`. Not part of the logged-in app. */
import { useEffect, useState } from 'react'
import { PlanCard } from '../../components/plan/PlanCard'
import { PlanTab } from '../../components/plan/PlanTab'
import { PlanQuestionsCard } from '../../components/PlanQuestionsCard'
import { useAppStore } from '../../stores/appStore'
import type { PlanPhase, PlanTask } from '../../types'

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

const FIXTURES: Record<string, () => void> = {
  ready: () => useAppStore.setState({
    planTitle: 'Add dark mode',
    planMarkdown: DOC,
    planPhase: 'ready' as PlanPhase,
    planRunId: 'preview-run',
    planVersion: 1,
    planTasks: [
      task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts' }),
      task({ id: '2', status: 'pending', detail: 'Add toggle to header', filename: 'Header.tsx' }),
      task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
    ],
  }),
  building: () => useAppStore.setState({
    planTitle: 'Add dark mode',
    planMarkdown: DOC,
    planPhase: 'implementing' as PlanPhase,
    planRunId: 'preview-run',
    planVersion: 1,
    planTasks: [
      task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 12, removed: 0 }),
      task({ id: '2', status: 'running', detail: 'Add toggle to header', filename: 'Header.tsx' }),
      task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
    ],
  }),
  partial: () => useAppStore.setState({
    planTitle: 'Add dark mode',
    planMarkdown: DOC,
    planPhase: 'blocked' as PlanPhase,
    planRunId: 'preview-run',
    planVersion: 1,
    planTasks: [
      task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 8, removed: 1 }),
      task({ id: '2', status: 'blocked', detail: 'Wire CSS variables', filename: 'app.css', result_summary: 'Could not find `--bg` in app.css' }),
      task({ id: '3', status: 'pending', detail: 'Persist preference', filename: 'theme.ts' }),
    ],
  }),
  failed: () => useAppStore.setState({
    planTitle: 'Add dark mode',
    planMarkdown: DOC,
    planPhase: 'ready' as PlanPhase,
    planRunId: 'preview-run',
    planVersion: 1,
    planTasks: [
      task({ id: '1', status: 'pending', detail: 'Create theme store', filename: 'theme.ts', result_summary: 'Build crashed: connection reset' }),
    ],
  }),
  complete: () => useAppStore.setState({
    planTitle: 'Add dark mode',
    planMarkdown: DOC,
    planPhase: 'complete' as PlanPhase,
    planRunId: 'preview-run',
    planVersion: 1,
    planTasks: [
      task({ id: '1', status: 'done', detail: 'Create theme store', filename: 'theme.ts', delivered: true, added: 12, removed: 0 }),
      task({ id: '2', status: 'done', detail: 'Add toggle to header', filename: 'Header.tsx', delivered: true, added: 4, removed: 1 }),
    ],
  }),
}

const QUESTION_FIXTURE = [
  { id: 'q1', question: 'Extend the existing theme or add a new store module?', options: [{ label: 'Extend theme', recommended: true }, { label: 'New module' }] },
  { id: 'q2', question: 'Which persistence API?', options: [{ label: 'localStorage' }, { label: 'session cookie' }] },
  { id: 'q3', question: 'Anything else to consider?', options: [] },
]

const SCENARIOS = ['ready', 'building', 'partial', 'failed', 'complete', 'questions'] as const

export default function PlanPreview() {
  const [scenario, setScenario] = useState<(typeof SCENARIOS)[number]>('ready')
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  const [width, setWidth] = useState<'wide' | 'phone'>('wide')
  const [surface, setSurface] = useState<'card' | 'tab'>('card')

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  useEffect(() => {
    if (scenario === 'questions') {
      useAppStore.setState({
        planPhase: 'idle',
        planTasks: [],
        planMarkdown: '',
        planTitle: 'Plan',
        planRunId: null,
      })
      return
    }
    FIXTURES[scenario]?.()
  }, [scenario])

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
          onClick={() => setSurface((v) => (v === 'card' ? 'tab' : 'card'))}
        >
          {surface === 'card' ? 'PlanCard' : 'Plan tab'}
        </button>
      </div>
      <div className={`mx-auto h-[calc(100vh-42px)] overflow-y-auto border-x border-border py-4 ${width === 'phone' ? 'w-[390px]' : 'w-full max-w-[1280px]'}`}>
        {scenario === 'questions' ? (
          <PlanQuestionsCard questions={QUESTION_FIXTURE} onSubmit={() => {}} />
        ) : surface === 'tab' ? (
          <PlanTab sessionId="preview-session" />
        ) : (
          <PlanCard />
        )}
      </div>
    </div>
  )
}