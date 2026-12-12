/**
 * Shared status poller for one session at a time.
 *
 * The poll interval depends on the status ("idle" stops polling). A caller
 * that changes the server state itself (start, stop, restart) must `poke` so
 * polling resumes. Without that, a poller that went quiet while idle never
 * sees the run it just started.
 */
export interface StatusPollerDeps<S> {
  fetchStatus: (sessionId: string) => Promise<S>
  onStatus: (sessionId: string, status: S) => void
  /** ms until the next poll, or null to stop polling. */
  delayMs: (status: S) => number | null
  errorDelayMs?: number
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
}

export interface StatusPoller {
  watch: (sessionId: string) => () => void
  /** Poll now and keep polling per `delayMs`. No-op when nobody watches this session. */
  poke: (sessionId: string) => void
}

export function createStatusPoller<S>(deps: StatusPollerDeps<S>): StatusPoller {
  const setTimer = deps.setTimer ?? ((fn, ms) => setTimeout(fn, ms))
  const clearTimer = deps.clearTimer ?? ((h) => clearTimeout(h as ReturnType<typeof setTimeout>))
  const errorDelay = deps.errorDelayMs ?? 5000

  let watchSessionId = ''
  let watchers = 0
  let timer: unknown = null
  let generation = 0
  let seq = 0

  function clear() {
    if (timer != null) clearTimer(timer)
    timer = null
  }

  async function tick(gen: number) {
    const sessionId = watchSessionId
    if (!sessionId || watchers <= 0 || gen !== generation) return
    const mine = ++seq
    try {
      const status = await deps.fetchStatus(sessionId)
      if (mine !== seq || gen !== generation || watchSessionId !== sessionId) return
      deps.onStatus(sessionId, status)
      const delay = deps.delayMs(status)
      if (delay == null || watchers <= 0) return
      timer = setTimer(() => { void tick(gen) }, delay)
    } catch {
      if (mine !== seq || gen !== generation || watchers <= 0) return
      timer = setTimer(() => { void tick(gen) }, errorDelay)
    }
  }

  return {
    watch(sessionId) {
      if (!sessionId) return () => {}
      if (watchSessionId !== sessionId) {
        generation += 1
        watchSessionId = sessionId
        clear()
        watchers = 0
      }
      watchers += 1
      const gen = generation
      if (watchers === 1) void tick(gen)
      let released = false
      return () => {
        if (released || generation !== gen) return
        released = true
        watchers = Math.max(0, watchers - 1)
        if (watchers === 0) {
          generation += 1
          clear()
        }
      }
    },
    poke(sessionId) {
      if (!sessionId || watchSessionId !== sessionId || watchers <= 0) return
      clear()
      void tick(generation)
    },
  }
}
