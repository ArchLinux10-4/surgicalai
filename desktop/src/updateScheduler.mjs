const SIX_HOURS_MS = 6 * 60 * 60 * 1000

export function createUpdateScheduler({
  check,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = clearTimeout,
  initialDelayMs = 3000,
  intervalMs = SIX_HOURS_MS,
  skip = () => false,
} = {}) {
  let initialHandle = null
  let intervalHandle = null
  let inFlight = false
  let installing = false
  const deferredLater = new Set()

  async function runOnce() {
    if (inFlight || installing || skip()) return
    inFlight = true
    try {
      await check({ deferredLater })
    } finally {
      inFlight = false
    }
  }

  return {
    runNow: runOnce,
    start() {
      initialHandle = setTimer(() => {
        initialHandle = null
        runOnce()
        intervalHandle = setTimer(function tick() {
          runOnce()
          intervalHandle = setTimer(tick, intervalMs)
        }, intervalMs)
      }, initialDelayMs)
    },
    stop() {
      if (initialHandle != null) clearTimer(initialHandle)
      if (intervalHandle != null) clearTimer(intervalHandle)
      initialHandle = null
      intervalHandle = null
    },
    setInstalling(value) {
      installing = !!value
    },
    noteLater(version) {
      if (version) deferredLater.add(String(version))
    },
    shouldDefer(version) {
      return deferredLater.has(String(version))
    },
  }
}