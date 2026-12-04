/** Dev-only fixture at `/?buildux=1`. Not part of the logged-in app. */
import { useEffect, useState } from 'react'
import { BuildLiveStack } from '../BuildLiveStack.tsx'
import { BuildRunHeader } from '../BuildRunHeader.tsx'
import { playBuildReplay } from './replay.ts'

const SESSION = 'buildux-preview'
if (!document.documentElement.dataset.theme) document.documentElement.dataset.theme = 'dark'
const SCENARIOS = ['edit-multi', 'edit-live', 'plan-build', 'agent', 'failed', 'stopped']

export default function BuildPreview() {
  const [scenario, setScenario] = useState('edit-multi')
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  const [width, setWidth] = useState<'wide' | 'phone'>('wide')

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  useEffect(() => {
    playBuildReplay(SESSION, scenario)
  }, [scenario])

  return (
    <div className="min-h-screen bg-base text-ink">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2 text-[12px]">
        {SCENARIOS.map((name) => (
          <button
            key={name}
            type="button"
            className={`rounded-md border px-2 py-1 ${scenario === name ? 'border-accent text-ink' : 'border-border text-muted'}`}
            onClick={() => setScenario(name)}
          >
            {name}
          </button>
        ))}
        <button type="button" className="rounded-md border border-border px-2 py-1 text-muted" onClick={() => setTheme((value) => value === 'dark' ? 'light' : 'dark')}>
          {theme}
        </button>
        <button type="button" className="rounded-md border border-border px-2 py-1 text-muted" onClick={() => setWidth((value) => value === 'wide' ? 'phone' : 'wide')}>
          {width === 'wide' ? '1280' : '390'}
        </button>
      </div>
      <div className={`mx-auto h-[calc(100vh-42px)] overflow-y-auto border-x border-border ${width === 'phone' ? 'w-[390px]' : 'w-full max-w-[1280px]'}`}>
        <BuildRunHeader sessionId={SESSION} />
        <BuildLiveStack sessionId={SESSION} isStreaming />
      </div>
    </div>
  )
}
