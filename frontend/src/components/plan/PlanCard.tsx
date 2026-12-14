import { useEffect, useState } from 'react'
import Check from '@mui/icons-material/Check'
import DescriptionOutlined from '@mui/icons-material/DescriptionOutlined'
import ErrorOutline from '@mui/icons-material/ErrorOutline'
import ExpandMore from '@mui/icons-material/ExpandMore'
import {
  planAction,
  planBody,
  planOverview,
  rowNote,
  rowState,
  rowText,
  todoSummary,
} from '../../lib/planCardModel'
import { usePlanBuild } from '../../lib/usePlanBuild'
import { AssistantMarkdown } from '../AssistantMarkdown'
import { rowChangeFor, rowChangeIndex, type RowChange } from '../../lib/planUpdateNote'
import { PlanLastChange, PlanStatusChip, PlanVersionChip } from './PlanUpdateNote'
import type { PlanTask } from '../../types'

const PRIMARY_BTN =
  'text-[12px] font-semibold px-3 py-1.5 rounded-lg text-white bg-accent hover:bg-accent/90 disabled:opacity-50 min-h-[44px] sm:min-h-0'

const BUILT_BTN =
  'text-[12px] font-semibold px-3 py-1.5 rounded-lg text-success bg-success/15 border border-success/30 inline-flex items-center gap-1 cursor-default min-h-[44px] sm:min-h-0'

function basename(path: string): string {
  const p = (path || '').trim()
  if (!p) return ''
  return p.split(/[/\\]/).pop() || p
}

export function RowIcon({ state }: { state: ReturnType<typeof rowState> }) {
  if (state === 'done') {
    return (
      <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center" aria-label="Done">
        <Check sx={{ fontSize: 14 }} className="text-success" />
      </span>
    )
  }
  if (state === 'running') {
    return (
      <span
        className="h-3.5 w-3.5 shrink-0 rounded-full border-2 border-accent border-t-transparent animate-spin motion-reduce:animate-none"
        aria-label="In progress"
      />
    )
  }
  if (state === 'blocked') {
    return (
      <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center" aria-label="Needs work">
        <ErrorOutline sx={{ fontSize: 14 }} className="text-danger" />
      </span>
    )
  }
  return (
    <span
      className="h-3.5 w-3.5 shrink-0 rounded-full border border-faint"
      aria-label="Not started"
    />
  )
}

export function TodoRow({ task, phase, change }: { task: PlanTask; phase: string; change?: RowChange | null }) {
  const state = rowState(task, phase as any)
  const note = rowNote(task, state)
  const file = basename(task.filename)
  return (
    <li role="listitem" className="px-3 py-2.5 min-h-[44px] sm:min-h-0">
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5">
          <RowIcon state={state} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-start gap-2">
            <span className="text-[13px] text-ink leading-snug">{rowText(task)}</span>
            {change ? (
              <span
                className={`shrink-0 self-center rounded px-1.5 py-px text-[9px] font-semibold uppercase tracking-wide ${
                  change === 'added' ? 'bg-success/15 text-success' : 'bg-accent/15 text-accent'
                }`}
              >
                {change === 'added' ? 'New' : 'Edited'}
              </span>
            ) : null}
            {file ? (
              <span className="ml-auto shrink-0 font-mono text-[10px] text-muted truncate max-w-[38%]" title={task.filename}>
                {file}
              </span>
            ) : null}
          </div>
          {task.delivered && (task.added || task.removed) ? (
            <div className="mt-0.5 text-[11px] font-mono text-muted tabular-nums">
              +{task.added || 0} −{task.removed || 0}
            </div>
          ) : null}
          {note ? (
            <div className="mt-0.5 text-[11px] text-danger/90 leading-snug">{note}</div>
          ) : null}
        </div>
      </div>
    </li>
  )
}

export function PlanCard({ sessionId, defaultDocOpen = false }: { sessionId: string | null; defaultDocOpen?: boolean }) {
  const {
    busy, downloading, continuing, build, stop, download, continueInNewChat, continueHint, continueBlocked,
    planBuildError, orphaned, missingFiles, planTitle, planPhase, planTasks, planMarkdown, chatTitle,
    planVersion, planStatus, lastUpdate, lastUpdateAt,
  } = usePlanBuild(sessionId)
  const [docOpen, setDocOpen] = useState(defaultDocOpen)
  const [todosOpen, setTodosOpen] = useState(planPhase !== 'complete')

  useEffect(() => {
    if (planPhase === 'complete') setTodosOpen(false)
    else setTodosOpen(true)
  }, [planPhase])

  const hasDoc = !!(planMarkdown || '').trim()
  const hasTasks = planPhase !== 'idle' && planTasks.length > 0
  if (planPhase === 'idle' || (!hasTasks && !hasDoc)) return null

  const action = planAction(planPhase, planTasks, busy || !!planStatus)
  const overview = planOverview(planMarkdown)
  const body = planBody(planMarkdown)
  const summary = todoSummary(planPhase, planTasks)
  const changeIndex = rowChangeIndex(lastUpdate)

  return (
    <div className="mx-3 mb-2 rounded-xl border border-border bg-surface overflow-hidden animate-slide-up motion-reduce:animate-none">
      <div className="flex items-center gap-2 px-3 py-2.5 border-b border-border/60">
        <DescriptionOutlined sx={{ fontSize: 16 }} className="text-muted shrink-0" aria-hidden />
        <span className="text-[11px] font-medium text-muted uppercase tracking-wide">Plan</span>
        <PlanVersionChip version={planVersion} />
        <PlanStatusChip status={planStatus} />
        {orphaned ? (
          <span className="text-[10px] text-muted">chat deleted</span>
        ) : null}
        <span className="flex-1" />
        {orphaned ? (
          <button type="button" className={PRIMARY_BTN} disabled={continuing || continueBlocked} title={continueHint || undefined} onClick={() => { void continueInNewChat() }}>
            {continuing ? 'Moving…' : 'Continue in new chat'}
          </button>
        ) : null}
        {!orphaned && action.kind === 'built' ? (
          <span className={BUILT_BTN} aria-label="Built">
            <Check sx={{ fontSize: 14 }} />
            {action.label}
          </span>
        ) : null}
        {!orphaned && action.kind === 'stop' ? (
          <button type="button" className="btn-danger min-h-[44px] sm:min-h-0" onClick={() => { void stop() }}>
            {action.label}
          </button>
        ) : null}
        {!orphaned && (action.kind === 'build' || action.kind === 'retry') ? (
          <button
            type="button"
            className={PRIMARY_BTN}
            disabled={action.disabled}
            onClick={build}
          >
            {busy ? 'Building…' : (planBuildError && action.kind === 'build' ? 'Try again' : action.label)}
          </button>
        ) : null}
      </div>
      {planBuildError ? (
        <div className="mx-3 mb-2 rounded-lg border border-danger/30 bg-danger/10 px-3 py-2 text-[12px] text-danger">
          {planBuildError}
        </div>
      ) : null}

      <div className="px-3 py-3">
        <h3 className="text-[14px] font-semibold text-ink leading-snug">{planTitle || 'Plan'}</h3>
        {orphaned ? (
          <p className="mt-1.5 text-[12px] text-muted leading-snug">
            {chatTitle ? `"${chatTitle}" was deleted. ` : 'This plan\'s chat was deleted. '}
            Continue in a new chat, attach the files, then Build.
            {continueHint ? ` ${continueHint}` : ''}
          </p>
        ) : null}
        {!orphaned && missingFiles.length > 0 ? (
          <p className="mt-1.5 text-[12px] text-muted leading-snug">
            Not attached in this chat: {missingFiles.slice(0, 4).join(', ')}
            {missingFiles.length > 4 ? '…' : ''}
          </p>
        ) : null}
        {overview ? (
          <p className="mt-1.5 text-[13px] text-muted leading-snug line-clamp-3">{overview}</p>
        ) : null}
        <PlanLastChange note={lastUpdate} at={lastUpdateAt} />
        {body ? (
          <button
            type="button"
            className="mt-2 text-[12px] font-medium text-accent hover:underline min-h-[44px] sm:min-h-0"
            aria-expanded={docOpen}
            onClick={() => setDocOpen((v) => !v)}
          >
            {docOpen ? 'Hide plan' : 'View plan'}
          </button>
        ) : null}
      </div>

      {docOpen && body ? (
        <div className="border-t border-border px-3 py-2">
          <AssistantMarkdown text={body} density="compact" />
          <button
            type="button"
            className="btn-ghost mt-2"
            disabled={downloading}
            onClick={() => { void download() }}
          >
            {downloading ? '…' : 'Download .md'}
          </button>
        </div>
      ) : null}

      {hasTasks ? (
        <div className="border-t border-border">
          <button
            type="button"
            className="flex w-full min-h-[44px] items-center gap-2 px-3 py-2.5 text-left hover:bg-overlay/40 sm:min-h-0"
            aria-expanded={todosOpen}
            onClick={() => setTodosOpen((v) => !v)}
          >
            <ExpandMore
              sx={{ fontSize: 18 }}
              className="text-muted shrink-0"
              style={{ transform: todosOpen ? 'rotate(180deg)' : undefined }}
            />
            <span className="text-[13px] font-medium text-ink" aria-live="polite">
              {summary || 'To-dos'}
            </span>
          </button>
          {todosOpen ? (
            <ul className="divide-y divide-border/40" role="list">
              {planTasks.map((t) => (
                <TodoRow key={t.id} task={t} phase={planPhase} change={rowChangeFor(changeIndex, t)} />
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}