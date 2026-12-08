import { useEffect } from 'react'
import { createBootBeacon } from '../lib/bootBeacon'

export function BootBeacon() {
  useEffect(() => {
    if (!globalThis.surgicalDesktop) return undefined
    const beacon = createBootBeacon({
      report: () => globalThis.surgicalDesktop?.bootOk?.(),
    })
    beacon.start()
    return () => beacon.cancel()
  }, [])
  return null
}