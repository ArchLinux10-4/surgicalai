import type { BrowserViewMode } from './browserStore'

export type ViewKind = 'native' | 'connecting' | 'elsewhere' | 'preview' | 'probing' | 'stream'

export function viewKind(opts: {
  desktop: boolean
  mode: 'native' | 'stream'
  viewMode: BrowserViewMode
  localHost: boolean
  frameable: boolean | null
  bridgeGaveUp: boolean
}): ViewKind {
  if (opts.desktop && opts.mode !== 'native' && !opts.bridgeGaveUp) return 'connecting'
  if (opts.mode === 'native') return opts.desktop ? 'native' : 'elsewhere'
  if (opts.viewMode === 'preview' && opts.localHost) {
    if (opts.frameable === null) return 'probing'
    if (opts.frameable === true) return 'preview'
  }
  return 'stream'
}

export function streamSocketOpen(kind: ViewKind): boolean {
  return kind === 'stream'
}