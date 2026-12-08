export type BootBeaconDeps = {
  delayMs?: number
  report: () => void
  setTimer?: (fn: () => void, ms: number) => ReturnType<typeof setTimeout>
  clearTimer?: (id: ReturnType<typeof setTimeout>) => void
}

export function createBootBeacon({
  delayMs = 8000,
  report,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}: BootBeaconDeps) {
  let handle: ReturnType<typeof setTimeout> | null = null
  let reported = false
  let cancelled = false
  return {
    start() {
      if (reported || cancelled || handle != null) return
      handle = setTimer(() => {
        handle = null
        if (cancelled || reported) return
        reported = true
        report()
      }, delayMs)
    },
    cancel() {
      cancelled = true
      if (handle != null) clearTimer(handle)
      handle = null
    },
  }
}