import React from 'react'
import { VIEWPORTS, browserStrings } from './strings'
import { useBrowserStore } from './browserStore'

interface Props {
  url: string
  frameKey: number
}

export function BrowserFrame({ url, frameKey }: Props) {
  const presetId = useBrowserStore((s) => s.presetId)
  const preset = VIEWPORTS.find((item) => item.id === presetId) || VIEWPORTS[0]
  const fixed = preset.w > 0
  const src = url || 'about:blank'

  return (
    <div className="relative flex flex-1 min-h-0 min-w-0 items-center justify-center bg-[#0c0e12]">
      <div
        className="relative flex h-full w-full items-center justify-center"
        style={fixed
          ? { width: preset.w, height: preset.h, maxWidth: '100%', maxHeight: '100%' }
          : undefined}
      >
        <iframe
          key={frameKey}
          src={src}
          title="Preview"
          className="h-full w-full border-0 bg-white"
          allow="clipboard-read; clipboard-write; fullscreen"
          style={fixed ? { width: preset.w, height: preset.h } : undefined}
        />
        <button
          type="button"
          className="absolute right-2 top-2 z-10 rounded-md border border-white/20 bg-black/70 px-2 py-1 text-[10px] text-white hover:bg-black/85"
          onClick={() => useBrowserStore.getState().setViewMode('stream')}
        >
          {browserStrings.stream}
        </button>
        <p className="pointer-events-none absolute bottom-2 left-1/2 max-w-lg -translate-x-1/2 rounded-md bg-black/60 px-2 py-1 text-center text-[10px] text-white/90">
          {browserStrings.previewHint}
        </p>
      </div>
    </div>
  )
}