// Read-only polling of Vercel / Railway project summaries so the sidebar deploy
// rail can show an active deployment without a provider panel or DeployWatcher
// being mounted. Each provider polls independently: it starts immediately,
// schedules the next request only after the current one settles, backs off on
// failures, and ignores anything that settles after cleanup.

export type DeployRailProvider = 'vercel' | 'railway'

/** Subset of the project summary payloads returned by the Vercel / Railway list routes. */
export interface ProjectSummary {
  latest_state?: string | null
  latest_status?: string | null
  [key: string]: unknown
}

export type ProjectReader = () => Promise<ProjectSummary[] | null | undefined>

export const ACTIVE_STATES: Record<DeployRailProvider, ReadonlySet<string>> = {
  vercel: new Set(['BUILDING', 'QUEUED', 'INITIALIZING']),
  railway: new Set(['BUILDING', 'QUEUED', 'INITIALIZING', 'DEPLOYING']),
}

export const DEFAULT_POLL_INTERVAL_MS = 5000
export const DEFAULT_MAX_BACKOFF_MS = 60000

/** Trim and upper-case a provider state; missing or non-string values become ''. */
export function normalizeDeployStatus(value: unknown): string {
  return typeof value === 'string' ? value.trim().toUpperCase() : ''
}

function projectState(provider: DeployRailProvider, project: ProjectSummary): unknown {
  if (!project || typeof project !== 'object') return undefined
  return provider === 'vercel' ? project.latest_state : project.latest_status
}

/** True if any returned project has a provider-specific active state. */
export function hasActiveDeploy(
  provider: DeployRailProvider,
  projects: ReadonlyArray<ProjectSummary> | null | undefined,
): boolean {
  if (!Array.isArray(projects)) return false
  const active = ACTIVE_STATES[provider]
  return projects.some(project => active.has(normalizeDeployStatus(projectState(provider, project))))
}

export interface DeployRailTimers {
  setTimeout: (handler: () => void, ms: number) => unknown
  clearTimeout: (handle: unknown) => void
}

export interface DeployRailPollOptions {
  provider: DeployRailProvider
  /** Injected project-summary reader (e.g. api.vercel.projects / api.railway.projects). */
  readProjects: ProjectReader
  /** Called after each successful poll with whether any project is actively deploying. */
  onUpdate: (active: boolean, provider: DeployRailProvider) => void
  /** Called after a failed poll; the last known state is left untouched. */
  onError?: (error: unknown, consecutiveFailures: number) => void
  /** Delay between successful polls. */
  intervalMs?: number
  /** Upper bound for the failure backoff delay. */
  maxBackoffMs?: number
  /** Optional timer injection; defaults to the global timers resolved at call time. */
  timers?: DeployRailTimers
}

function defaultTimers(): DeployRailTimers {
  return {
    setTimeout: (handler, ms) => globalThis.setTimeout(handler, ms),
    clearTimeout: handle => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
  }
}

export function backoffDelayMs(
  failures: number,
  intervalMs: number = DEFAULT_POLL_INTERVAL_MS,
  maxBackoffMs: number = DEFAULT_MAX_BACKOFF_MS,
): number {
  if (failures <= 0) return intervalMs
  const exponent = Math.min(failures - 1, 16)
  return Math.min(maxBackoffMs, intervalMs * 2 ** exponent)
}

/**
 * Start polling one provider. Returns a cleanup function; after it is called no
 * further requests are scheduled and any in-flight result is ignored.
 */
export function startDeployRailPoll(options: DeployRailPollOptions): () => void {
  const {
    provider,
    readProjects,
    onUpdate,
    onError,
    intervalMs = DEFAULT_POLL_INTERVAL_MS,
    maxBackoffMs = DEFAULT_MAX_BACKOFF_MS,
  } = options
  const timers = options.timers ?? defaultTimers()

  let stopped = false
  let inFlight = false
  let failures = 0
  let timer: unknown = null

  const schedule = (delay: number) => {
    if (stopped) return
    timer = timers.setTimeout(() => {
      timer = null
      void poll()
    }, delay)
  }

  const poll = async () => {
    if (stopped || inFlight) return
    inFlight = true
    let projects: ProjectSummary[] | null | undefined
    let failed = false
    let failure: unknown
    try {
      projects = await readProjects()
    } catch (error) {
      failed = true
      failure = error
    } finally {
      inFlight = false
    }

    if (stopped) return

    if (failed) {
      failures += 1
      try {
        onError?.(failure, failures)
      } catch {
        // Error observers must not break the polling loop.
      }
    } else {
      failures = 0
      try {
        onUpdate(hasActiveDeploy(provider, projects), provider)
      } catch {
        // Update observers must not break the polling loop.
      }
    }

    if (stopped) return
    schedule(backoffDelayMs(failures, intervalMs, maxBackoffMs))
  }

  void poll()

  return () => {
    if (stopped) return
    stopped = true
    if (timer !== null) {
      timers.clearTimeout(timer)
      timer = null
    }
  }
}

/** Alias kept for callers that use the longer name. */
export const startDeployRailPolling = startDeployRailPoll

export interface DeployRailPollsOptions {
  readers: Record<DeployRailProvider, ProjectReader>
  onUpdate: (provider: DeployRailProvider, active: boolean) => void
  onError?: (provider: DeployRailProvider, error: unknown, consecutiveFailures: number) => void
  intervalMs?: number
  maxBackoffMs?: number
  timers?: DeployRailTimers
}

/**
 * Start independent polls for both providers. Neither provider waits on the
 * other; one cleanup function stops both.
 */
export function startDeployRailPolls(options: DeployRailPollsOptions): () => void {
  const providers: DeployRailProvider[] = ['vercel', 'railway']
  const stops = providers.map(provider =>
    startDeployRailPoll({
      provider,
      readProjects: options.readers[provider],
      onUpdate: active => options.onUpdate(provider, active),
      onError: options.onError
        ? (error, failures) => options.onError?.(provider, error, failures)
        : undefined,
      intervalMs: options.intervalMs,
      maxBackoffMs: options.maxBackoffMs,
      timers: options.timers,
    }),
  )
  return () => {
    for (const stop of stops) stop()
  }
}
