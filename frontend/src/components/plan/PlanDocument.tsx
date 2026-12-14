import { useEffect, useState } from 'react'
import Check from '@mui/icons-material/Check'
import DescriptionOutlined from '@mui/icons-material/DescriptionOutlined'
import ExpandMore from '@mui/icons-material/ExpandMore'
import { AssistantMarkdown } from '../AssistantMarkdown'
import { planAction, planDocumentBody, todoSummary } from '../../lib/planCardModel'
import { usePlanBuild } from '../../lib/usePlanBuild'
import { useAppStore } from '../../stores/appStore'
import { TodoRow } from './PlanCard'
import { rowChangeFor, rowChangeIndex } from '../../lib/planUpdateNote'
import { PlanLastChange, PlanStatusChip, PlanVersionChip } from './PlanUpdateNote'

const PRIMARY_BTN =
  'shrink-0 whitespace-nowrap text-[12px] font-semibold px-3 py-1.5 rounded-lg text-white bg-accent hover:bg-accent/90 disabled:opacity-50'

const READY_BUILD_BTN =
  'shrink-0 whitespace-nowrap text-[12px] font-semibold px-3 py-1.5 rounded-lg text-white bg-success hover:bg-success/90 disabled:opacity-50'

const BUILT_BTN =
  'shrink-0 whitespace-nowrap text-[12px] font-semibold px-3 py-1.5 rounded-lg text-success bg-success/15 border border-success/30 inline-flex items-center gap-1 cursor-default'

export function PlanDocument({ planId }: { planId: string }) {
  const meta = useAppStore((s) => s.planMeta[planId])
  const sessionId = meta?.sessionId || null
  const {
    busy, downloading, continuing, build, stop, download, continueInNewChat, continueHint, continueBlocked,
    planBuildError, orphaned, missingFiles, planTitle, planPhase, planTasks, planMarkdown, chatTitle,
    planVersion, planStatus, lastUpdate, lastUpdateAt,
  } = usePlanBuild(sessionId)
  const [todosOpen, setTodosOpen] = useState(planPhase !== 'complete')
  useEffect(() => {
    setTodosOpen(planPhase !== 'complete')
  }, [planPhase])
  const body = planDocumentBody(planMarkdown, planTitle)
  const action = planAction(planPhase, planTasks, busy || !!planStatus)
  const summary = todoSummary(planPhase, planTasks)
  const hasTasks = planPhase !== 'idle' && planTasks.length > 0
  const changeIndex = rowChangeIndex(lastUpdate)

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="sticky top-0 z-10 flex items-center gap-2 border-b border-border bg-base/95 px-4 py-2.5 backdrop-blur sm:px-5">
        <DescriptionOutlined sx={{ fontSize: 16 }} className="shrink-0 text-muted" aria-hidden />
        <span className="min-w-0 flex-1 truncate text-[12px] text-muted">
          Plan <span className="text-muted/50">›</span> <span className="text-ink">{planTitle || 'Plan'}</span>
        </span>
        <PlanVersionChip version={planVersion} />
        <PlanStatusChip status={planStatus} />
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
          <button type="button" className="btn-danger shrink-0 whitespace-nowrap" onClick={() => { void stop() }}>
            {action.label}
          </button>
        ) : null}
        {!orphaned && (action.kind === 'build' || action.kind === 'retry') ? (
          <button
            type="button"
            className={action.kind === 'build' && !action.disabled ? READY_BUILD_BTN : PRIMARY_BTN}
            disabled={action.disabled}
            onClick={build}
          >
            {busy ? 'Building…' : (planBuildError && action.kind === 'build' ? 'Try again' : action.label)}
          </button>
        ) : null}
        <button type="button" className="btn-ghost shrink-0 whitespace-nowrap" disabled={downloading || (!sessionId && !planId)} onClick={() => { void download() }}>
          {downloading ? '…' : 'Download .md'}
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <article className="plan-doc-prose mx-auto max-w-[760px] px-8 py-8 sm:px-10">
          <h1 className="text-ink">{planTitle || 'Plan'}</h1>
          <PlanLastChange note={lastUpdate} at={lastUpdateAt} />
          {orphaned ? (
            <p className="mt-3 text-[13px] text-muted">
              {chatTitle ? `"${chatTitle}" was deleted. ` : 'This plan\'s chat was deleted. '}
              Continue in a new chat, attach the files, then Build.
              {continueHint ? ` ${continueHint}` : ''}
            </p>
          ) : null}
          {!orphaned && missingFiles.length > 0 ? (
            <p className="mt-3 text-[13px] text-muted">
              Not attached in this chat: {missingFiles.slice(0, 4).join(', ')}
              {missingFiles.length > 4 ? '…' : ''}
            </p>
          ) : null}
          {planBuildError ? (
            <div className="mt-3 rounded-lg border border-danger/30 bg-danger/10 px-3 py-2 text-[12px] text-danger">
              {planBuildError}
            </div>
          ) : null}
          {hasTasks ? (
            <div className="mt-5 rounded-xl border border-border">
              <button
                type="button"
                className="flex w-full items-center gap-2 px-3 py-2.5 text-left hover:bg-overlay/40"
                aria-expanded={todosOpen}
                onClick={() => setTodosOpen((v) => !v)}
              >
                <ExpandMore
                  sx={{ fontSize: 18 }}
                  className="shrink-0 text-muted"
                  style={{ transform: todosOpen ? 'rotate(180deg)' : undefined }}
                />
                <span className="text-[13px] font-medium text-ink">{summary || 'To-dos'}</span>
              </button>
              {todosOpen ? (
                <ul className="divide-y divide-border/40" role="list">
                  {planTasks.map((task) => (
                    <TodoRow key={task.id} task={task} phase={planPhase} change={rowChangeFor(changeIndex, task)} />
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          {body ? (
            <div className="mt-6">
              <AssistantMarkdown text={body} density="compact" />
            </div>
          ) : (
            <p className="mt-6 text-[13px] text-muted">This plan has no write-up yet.</p>
          )}
        </article>
      </div>
    </div>
  )
}
