import { useCallback, useEffect, useRef, useState } from 'react'
import { desktop } from './browserClient'
import { fitViewport, nextPhase, occludedByRects, samplePoints } from './nativeLayout'
import { useBrowserStore } from './browserStore'
import { browserStrings, VIEWPORTS } from './strings'

let lastCover = ''

function coverReason(why: string): true {
  if (why !== lastCover) {
    lastCover = why
    console.debug('[native-browser] covered by', why)
  }
  return true
}

export function BrowserNative({ onNavigate, onReload }: {
  onNavigate: (url: string) => void
  onReload: () => void
}) {
  const hostRef = useRef<HTMLDivElement>(null)
  const [standIn, setStandIn] = useState('')
  const displayUrl = useBrowserStore((s) => s.displayUrl)
  const navError = useBrowserStore((s) => s.navError)
  const loading = useBrowserStore((s) => s.loading)
  const presetId = useBrowserStore((s) => s.presetId)
  // Where the page sits inside the panel; null while it fills the panel.
  const [frame, setFrame] = useState<{ left: number; top: number; width: number; height: number } | null>(null)

  const blockRef = useRef(true)
  const loadingRef = useRef(false)
  const phase = useRef<'covered' | 'covering' | 'live'>('covered')
  const occludedRef = useRef(false)
  const lastCheck = useRef(0)
  const lastShot = useRef(0)
  const lastBounds = useRef('')

  useEffect(() => {
    blockRef.current = !displayUrl || !!navError
  }, [displayUrl, navError])

  useEffect(() => {
    loadingRef.current = loading
  }, [loading])

  useEffect(() => {
    setStandIn('')
  }, [displayUrl, presetId])

  const occluded = useCallback(() => {
    const host = hostRef.current
    if (!host) return false
    const rect = host.getBoundingClientRect()
    for (const { x, y } of samplePoints(rect)) {
      const el = document.elementFromPoint(x, y)
      if (el && !host.contains(el)) {
        return coverReason(`${el.tagName}.${String(el.className).slice(0, 60)}`)
      }
    }
    const occluderRects = Array.from(document.querySelectorAll('[data-native-occluder]'))
      .map((el) => el.getBoundingClientRect())
    if (occludedByRects(rect, occluderRects)) return coverReason('occluder')
    lastCover = ''
    return false
  }, [])

  useEffect(() => {
    const api = desktop
    if (!api) return
    let raf = 0
    let dirty = true
    const mo = new MutationObserver(() => { dirty = true })
    mo.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['class', 'style', 'hidden'],
    })

    const tick = async (now: number) => {
      const host = hostRef.current
      if (host) {
        const rect = host.getBoundingClientRect()
        const { presetId: chosen } = useBrowserStore.getState()
        const fitted = fitViewport(rect, VIEWPORTS.find((v) => v.id === chosen))
        const boundsKey = [fitted.x, fitted.y, fitted.width, fitted.height, fitted.device?.scale, fitted.device?.width].join('|')
        const boundsChanged = boundsKey !== lastBounds.current
        if (boundsChanged) {
          lastBounds.current = boundsKey
          api.setBrowserBounds(fitted)
          const full = fitted.width === rect.width && fitted.height === rect.height
          setFrame(full ? null : {
            left: fitted.x - rect.x,
            top: fitted.y - rect.y,
            width: fitted.width,
            height: fitted.height,
          })
        }
        if (dirty || boundsChanged || now - lastCheck.current > 200) {
          occludedRef.current = occluded()
          dirty = false
          lastCheck.current = now
        }
        const cover = blockRef.current || occludedRef.current
        const transition = nextPhase(phase.current, cover)
        if (transition === 'covering') {
          phase.current = 'covering'
          if (!blockRef.current) {
            const url = await api.captureBrowser()
            if (url) setStandIn(url)
          }
          await new Promise<void>((resolve) => { requestAnimationFrame(() => resolve()) })
          api.setBrowserVisible(false)
          phase.current = 'covered'
        } else if (transition === 'live') {
          phase.current = 'live'
          api.setBrowserVisible(true)
        } else if (
          phase.current === 'live'
          && !cover
          && now - lastShot.current > 1000
          && !loadingRef.current
        ) {
          lastShot.current = now
          void api.captureBrowser().then((url) => url && setStandIn(url))
        }
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => {
      cancelAnimationFrame(raf)
      mo.disconnect()
      api.setBrowserVisible(false)
    }
  }, [occluded])

  return (
    <div ref={hostRef} data-browser-native className="relative flex min-h-0 flex-1 bg-base">
      {standIn && (
        <img
          src={standIn}
          alt=""
          className={`pointer-events-none absolute object-fill ${frame ? '' : 'inset-0 h-full w-full'}`}
          style={frame ?? undefined}
        />
      )}
      {!displayUrl && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center">
          <p className="text-sm font-semibold text-ink">{browserStrings.emptyTitle}</p>
          <p className="max-w-md text-[12px] text-muted">{browserStrings.emptyBody}</p>
        </div>
      )}
      {navError && (
        <div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-base/90 px-6 text-center text-[12px]">
          <div className="font-semibold text-ink">{browserStrings.navErrorTitle}</div>
          <p className="text-muted">{navError}</p>
          <button
            type="button"
            className="rounded-md border border-border px-3 py-1.5 text-ink hover:bg-overlay"
            onClick={() => {
              const url = displayUrl
              if (url) onNavigate(url)
              else onReload()
            }}
          >
            {browserStrings.retry}
          </button>
        </div>
      )}
      {loading && displayUrl && !navError && (
        <div className="pointer-events-none absolute left-2 top-2 rounded bg-black/50 px-2 py-0.5 text-[10px] text-white">
          {browserStrings.connecting}
        </div>
      )}
    </div>
  )
}