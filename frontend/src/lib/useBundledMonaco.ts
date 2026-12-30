import { useEffect, useState } from 'react'
import { loader } from '@monaco-editor/react'

let loading: Promise<void> | null = null

async function loadLocalCopy() {
  const [monaco, worker] = await Promise.all([
    import('monaco-editor'),
    import('monaco-editor/esm/vs/editor/editor.worker?worker'),
  ])
  ;(self as any).MonacoEnvironment = { getWorker: () => new worker.default() }
  loader.config({ monaco })
}

/**
 * The editor package downloads Monaco from a public CDN. Offline, use the copy
 * that ships with the app. Returns false until the editor may be mounted.
 */
export function useBundledMonaco(offline: boolean): boolean {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    if (!offline) return
    let cancelled = false
    loading ??= loadLocalCopy()
    void loading.then(() => { if (!cancelled) setReady(true) })
    return () => { cancelled = true }
  }, [offline])
  return !offline || ready
}
