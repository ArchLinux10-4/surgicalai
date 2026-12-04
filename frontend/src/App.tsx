import React, { useEffect } from 'react'
import './buildux/ingest'

const BuildPreview = import.meta.env.DEV
  ? React.lazy(() => import('./buildux/dev/BuildPreview.tsx'))
  : null
const PlanPreview = import.meta.env.DEV
  ? React.lazy(() => import('./lib/dev/PlanPreview.tsx'))
  : null
const EmptyPreview = import.meta.env.DEV
  ? React.lazy(() => import('./lib/dev/EmptyPreview.tsx'))
  : null
import { Layout } from './components/Layout'
import { MobileLayout } from './components/mobile/MobileLayout'
import { SettingsModal } from './components/SettingsModal'
import { Toaster } from './components/Toast'
import { useAppStore } from './stores/appStore'
import { useAuthStore } from './stores/authStore'
import { api } from './api/client'
import { LandingPage } from './pages/LandingPage'
import { LoginPage } from './pages/LoginPage'

// Detect mobile viewport — the ONLY change to existing App.tsx logic.
// Desktop (>768px) → Layout (unchanged). Mobile (≤768px) → MobileLayout (new, isolated).
function useIsMobile() {
  const [isMobile, setIsMobile] = React.useState(
    () => typeof window !== 'undefined' && window.innerWidth <= 768
  )
  useEffect(() => {
    const mq = window.matchMedia('(max-width: 768px)')
    const handler = (e: MediaQueryListEvent) => setIsMobile(e.matches)
    mq.addEventListener('change', handler)
    return () => mq.removeEventListener('change', handler)
  }, [])
  return isMobile
}

export default function App() {
  const { setSettings, settings, setSettingsOpen } = useAppStore()
  const { isAuthenticated } = useAuthStore()
  const [settingsLoaded, setSettingsLoaded] = React.useState(false)
  const isMobile = useIsMobile()

  // Only fetch settings when actually authenticated.
  // This prevents the banner from flashing on the login screen when a stale
  // token lingers in localStorage before the auto-logout 401 fires.
  useEffect(() => {
    if (!isAuthenticated) {
      setSettingsLoaded(false)
      return
    }
    setSettingsLoaded(false)
    api.settings.get()
      .then((s) => { setSettings(s); setSettingsLoaded(true) })
      .catch(() => setSettingsLoaded(true))
  }, [isAuthenticated])

  if (BuildPreview && new URLSearchParams(window.location.search).get('buildux') === '1') {
    return (
      <React.Suspense fallback={null}>
        <BuildPreview />
      </React.Suspense>
    )
  }

  if (PlanPreview && new URLSearchParams(window.location.search).get('plan') === '1') {
    return (
      <React.Suspense fallback={null}>
        <PlanPreview />
      </React.Suspense>
    )
  }

  if (EmptyPreview && new URLSearchParams(window.location.search).get('empty') === '1') {
    return (
      <React.Suspense fallback={null}>
        <EmptyPreview />
      </React.Suspense>
    )
  }

  // ── Routing for unauthenticated users ──────────────────────────────────────
  // /login  → LoginPage (terminal design)
  // /       → LandingPage (marketing homepage)
  // After login, isAuthenticated becomes true → falls through to authenticated app below
  if (!isAuthenticated) {
    if (window.location.pathname === '/login') return <LoginPage />
    return <LandingPage />
  }

  // ── Authenticated app ──────────────────────────────────────────────────────
  return (
    <div className="h-screen flex flex-col bg-base text-ink overflow-hidden">
      {isAuthenticated && settingsLoaded && !settings?.openai_api_key_set && !(settings as any)?.anthropic_api_key_set && (
        <div className="flex items-center gap-3 px-4 py-2 bg-surface border-b border-orange/30 text-orange text-xs">
          <span className="text-base">⚠️</span>
          <span className="font-medium">No API keys configured — add an OpenAI or Anthropic key to enable AI features.</span>
          <button
            onClick={() => setSettingsOpen(true)}
            className="ml-auto px-3 py-1 rounded-md bg-orange text-base text-xs font-bold hover:bg-orange/90 transition-colors"
          >
            Add Key →
          </button>
        </div>
      )}
      {/* Mobile and desktop routes are fully isolated — no shared component tree */}
      {isMobile ? <MobileLayout /> : <Layout />}
      <SettingsModal />
      <Toaster />
    </div>
  )
}
