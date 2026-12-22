import { useEffect } from 'react'

type Provider = 'vercel' | 'railway'

// Only the fields this hook reads from each /projects row.
interface ProjectRow {
  latest_state?: string | null
  latest_status?: string | null
  latest_created?: number | string | null
  latest_is_live?: boolean
}

const PROVIDERS: Provider[] = ['vercel', 'railway']

// Vercel's endpoint makes two upstream calls per poll, so stay at 20s or longer.
const POLL_MS = 20_000
const MAX_AGE_MS = 30 * 60 * 1000

const ACTIVE_STATES: Record<Provider, ReadonlySet<string>> = {
  vercel: new Set(['QUEUED', 'INITIALIZING', 'BUILDING']),
  railway: new Set(['QUEUED', 'WAITING', 'INITIALIZING', 'BUILDING', 'DEPLOYING']),
}

// Vercel sends epoch milliseconds; Railway sends an ISO string.
function startedAtMs(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  if (typeof value === 'string' && value) {
    const ms = Date.parse(value)
    return Number.isNaN(ms) ? null : ms
  }
  return null
}

function isActiveProject(provider: Provider, project: ProjectRow, now: number): boolean {
  // Vercel's cached latestDeployments row can stay stale; only trust the live v6 row.
  if (provider === 'vercel' && project.latest_is_live !== true) return false
  const raw = provider === 'vercel' ? project.latest_state : project.latest_status
  if (!ACTIVE_STATES[provider].has(String(raw ?? '').toUpperCase())) return false
  const started = startedAtMs(project.latest_created)
  return started !== null && now - started <= MAX_AGE_MS
}

/**
 * Polls each provider independently and mirrors "a deploy is active" into
 * appStore.deployActive, so the rail dot lights up without a panel open.
 * A failed poll (no token, network error) clears that provider's flag.
 *
 * The api client and the store are loaded with dynamic import() inside the
 * effect; both modules are already in the main bundle, so this adds no chunk.
 */
export function useDeployActivity(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return

    let disposed = false
    let timer: ReturnType<typeof setInterval> | undefined
    let onVisibility: (() => void) | undefined
    const store: { set?: (provider: Provider, active: boolean) => void } = {}

    Promise.all([import('../api/client'), import('../stores/appStore')])
      .then(([{ api }, { useAppStore }]) => {
        if (disposed) return
        const setDeployActive = useAppStore.getState().setDeployActive
        store.set = setDeployActive

        const fetchers: Record<Provider, () => Promise<{ projects?: ProjectRow[] }>> = {
          vercel: () => api.vercel.projects(),
          railway: () => api.railway.projects(),
        }
        const inFlight: Record<Provider, boolean> = { vercel: false, railway: false }

        const poll = async (provider: Provider) => {
          if (inFlight[provider]) return
          inFlight[provider] = true
          try {
            const data = await fetchers[provider]()
            if (disposed) return
            const now = Date.now()
            const projects = Array.isArray(data?.projects) ? data.projects : []
            setDeployActive(provider, projects.some((p) => isActiveProject(provider, p, now)))
          } catch {
            // Not connected or transient failure: never show a dot we cannot confirm.
            if (!disposed) setDeployActive(provider, false)
          } finally {
            inFlight[provider] = false
          }
        }

        const tick = () => {
          if (document.visibilityState === 'hidden') return
          PROVIDERS.forEach((p) => { void poll(p) })
        }

        onVisibility = tick
        tick()
        timer = setInterval(tick, POLL_MS)
        document.addEventListener('visibilitychange', tick)
      })
      .catch((err) => {
        console.error('useDeployActivity: failed to load deploy polling modules', err)
      })

    return () => {
      disposed = true
      if (timer !== undefined) clearInterval(timer)
      if (onVisibility) document.removeEventListener('visibilitychange', onVisibility)
      PROVIDERS.forEach((p) => store.set?.(p, false))
    }
  }, [enabled])
}
