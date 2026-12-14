import { useCallback, useEffect, useRef, useState } from 'react'
import { browserApi, desktop, missingBrowser } from './browserClient'
import { BrowserNative } from './BrowserNative'
import { applyStatus, useBrowserSocket } from './useBrowserSocket'
import { useBrowserStore } from './browserStore'
import { AddressBar } from './AddressBar'
import { AgentBanner } from './AgentBanner'
import { ProjectPreviewBanner } from './ProjectPreviewBanner'
import { TabStrip } from './TabStrip'
import { BrowserViewport } from './BrowserViewport'
import { BrowserFrame } from './BrowserFrame'
import { ConsoleDrawer } from './ConsoleDrawer'
import { StyleInspector } from './StyleInspector'
import { PickHandoff } from './PickHandoff'
import { browserStrings } from './strings'
import { isLocalPreviewHost, normalizeUrl } from './input'
import { useAppStore } from '../stores/appStore'
import { streamSocketOpen, viewKind } from './browserView'
import { takePending } from './pendingNavigate'
import { nextRestore } from './lastUrlRestore'

function previewOrigin(url: string): string {
  try {
    return new URL(url).origin
  } catch {
    return ''
  }
}

export function BrowserTab() {
  const [box, setBox] = useState<{ w: number; h: number; dpr: number } | null>(null)
  const [bridgeGaveUp, setBridgeGaveUp] = useState(false)
  const [started, setStarted] = useState(false)
  const lastNonce = useRef(0)
  const restoreHandled = useRef(false)
  const viewMode = useBrowserStore((s) => s.viewMode)
  const mode = useBrowserStore((s) => s.mode)
  const frameable = useBrowserStore((s) => s.frameable)
  const displayUrl = useBrowserStore((s) => s.displayUrl)
  const previewFrameKey = useBrowserStore((s) => s.previewFrameKey)
  const pickMode = useBrowserStore((s) => s.pickMode)
  const localHost = isLocalPreviewHost(displayUrl)
  const kind = viewKind({
    desktop: !!desktop,
    mode,
    viewMode,
    localHost,
    frameable,
    bridgeGaveUp,
  })
  const previewActive = kind === 'preview'
  const streamOpen = streamSocketOpen(kind)
  const eventsOnly = kind === 'native'
  const { send } = useBrowserSocket(streamOpen || eventsOnly, eventsOnly ? null : box, eventsOnly)
  const onBox = useCallback((next: { w: number; h: number; dpr: number }) => {
    setBox((prev) => (prev && prev.w === next.w && prev.h === next.h && prev.dpr === next.dpr ? prev : next))
  }, [])
  const lastError = useBrowserStore((s) => s.lastError)
  const starting = useBrowserStore((s) => s.starting)
  const pending = useBrowserStore((s) => s.pendingNavigate)

  useEffect(() => {
    if (mode === 'native') setBridgeGaveUp(false)
  }, [mode])

  useEffect(() => {
    if (!desktop || mode === 'native') return
    const timer = window.setTimeout(() => setBridgeGaveUp(true), 6000)
    return () => window.clearTimeout(timer)
  }, [mode, desktop])

  useEffect(() => {
    desktop?.onShortcut((name) => {
      if (name === 'focusAddress') useBrowserStore.getState().requestAddressFocus()
    })
  }, [])

  useEffect(() => {
    let cancelled = false
    useBrowserStore.setState({ starting: true, lastError: null, navError: null })
    browserApi.start()
      .then((status) => {
        if (cancelled) return
        applyStatus(status)
        useBrowserStore.setState({ starting: false, sessionUsed: true })
        setStarted(true)
      })
      .catch((err: any) => {
        if (cancelled) return
        useBrowserStore.setState({ starting: false, lastError: err?.message || browserStrings.missingTitle })
        setStarted(true)
      })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    if (kind === 'native' || !displayUrl || !localHost) {
      useBrowserStore.getState().setFrameable(null)
      return
    }
    const origin = previewOrigin(displayUrl)
    const cached = useBrowserStore.getState().cachedFrameable(origin)
    if (cached !== undefined) useBrowserStore.getState().setFrameable(cached)
    let cancelled = false
    browserApi.frameable(displayUrl)
      .then((res) => {
        if (cancelled) return
        const ok = !!res.frameable || res.reason === 'unreachable'
        useBrowserStore.getState().rememberFrameable(origin, ok)
        if (!res.frameable && res.reason !== 'unreachable' && displayUrl) {
          browserApi.navigate(displayUrl).then(applyStatus).catch(() => {})
        }
      })
      .catch(() => {
        if (!cancelled) useBrowserStore.getState().rememberFrameable(origin, false)
      })
    return () => { cancelled = true }
  }, [displayUrl, kind, localHost])

  useEffect(() => {
    if (kind === 'native' || !pickMode || viewMode === 'stream') return
    useBrowserStore.getState().setViewMode('stream')
    const url = displayUrl || useBrowserStore.getState().lastUrl(useAppStore.getState().activeSessions)
    if (url) {
      browserApi.previewUrl(url).catch(() => {})
      browserApi.navigate(url).then(applyStatus).catch(() => {})
    }
  }, [pickMode, viewMode, displayUrl, kind])

  useEffect(() => {
    // Only when the panel first opens on a blank browser; a new tab opened later stays blank.
    const step = nextRestore(kind, displayUrl, restoreHandled.current)
    restoreHandled.current = step.handled
    if (!step.restore) return
    const url = useBrowserStore.getState().lastUrl(useAppStore.getState().activeSessions)
    if (!url) return
    const normalized = normalizeUrl(url)
    useBrowserStore.setState({ navError: null, loading: true })
    browserApi.navigate(normalized).then(applyStatus).catch(() => {})
    desktop?.focusBrowser()
  }, [kind, displayUrl])

  const navigate = (url: string) => {
    const normalized = normalizeUrl(url)
    useBrowserStore.setState({ navError: null, loading: true })
    const usePreview = viewMode === 'preview' && isLocalPreviewHost(normalized)
      && useBrowserStore.getState().frameable !== false
    if (usePreview) {
      browserApi.previewUrl(normalized).catch(() => {})
      useBrowserStore.setState({ displayUrl: normalized, loading: false })
      return
    }
    browserApi.navigate(normalized).then(applyStatus).catch((err: any) => {
      useBrowserStore.setState({ loading: false, navError: err?.message || browserStrings.navErrorTitle })
    })
    if (kind === 'native') desktop?.focusBrowser()
  }

  useEffect(() => {
    const url = takePending(started, pending, lastNonce.current)
    if (!url || !pending) return
    lastNonce.current = pending.nonce
    navigate(url)
    useBrowserStore.getState().clearPendingNavigate()
  }, [started, pending])

  const reload = () => {
    if (previewActive) {
      useBrowserStore.getState().bumpPreviewFrame()
      return
    }
    browserApi.reload().then(applyStatus).catch(() => {})
  }

  const renderMain = () => {
    if (kind === 'native') {
      return <BrowserNative onNavigate={navigate} onReload={reload} />
    }
    if (kind === 'connecting') {
      return (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 px-6 text-center">
          <p className="text-sm text-muted">{browserStrings.desktopConnecting}</p>
        </div>
      )
    }
    if (kind === 'preview') {
      return <BrowserFrame url={displayUrl} frameKey={previewFrameKey} />
    }
    if (kind === 'probing') {
      return (
        <div className="flex flex-1 items-center justify-center text-sm text-muted">
          {browserStrings.connecting}
        </div>
      )
    }
    return (
      <BrowserViewport box={box} onBox={onBox} send={send} onNavigate={navigate} onReload={reload} />
    )
  }

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <TabStrip />
      <AddressBar onNavigate={navigate} onReload={reload} previewActive={previewActive} />
      <AgentBanner />
      <ProjectPreviewBanner />
      {bridgeGaveUp && desktop && mode !== 'native' && (
        <div className="border-b border-border bg-surface/90 px-3 py-1 text-center text-[11px] text-muted">
          {browserStrings.nativeFallbackBanner}
        </div>
      )}
      {missingBrowser(lastError) && !starting ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 px-6 text-center">
          <p className="text-sm font-semibold text-ink">{browserStrings.missingTitle}</p>
          <p className="max-w-md text-[12px] text-muted">{browserStrings.missingBody}</p>
        </div>
      ) : kind === 'elsewhere' ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 px-6 text-center">
          <p className="text-sm font-semibold text-ink">{browserStrings.desktopElsewhereTitle}</p>
          <p className="max-w-md text-[12px] text-muted">{browserStrings.desktopElsewhereBody}</p>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1">
          <div className="flex min-w-0 flex-1 flex-col">
            {renderMain()}
            <ConsoleDrawer />
          </div>
          <StyleInspector />
        </div>
      )}
      <PickHandoff />
    </div>
  )
}