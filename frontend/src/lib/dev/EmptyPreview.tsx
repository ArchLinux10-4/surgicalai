/** Dev-only empty-state fixtures at `/?empty=1`. */
import { useState } from 'react'
import { ChatEmptyState } from '../../components/ChatEmptyState'

if (!document.documentElement.dataset.theme) document.documentElement.dataset.theme = 'dark'

const VARIANTS = ['hosted', 'local', 'folder'] as const

export default function EmptyPreview() {
  const [variant, setVariant] = useState<(typeof VARIANTS)[number]>('local')

  return (
    <div className="h-screen bg-base text-ink flex flex-col">
      <div className="shrink-0 flex gap-2 p-3 border-b border-border bg-surface">
        {VARIANTS.map((v) => (
          <button
            key={v}
            type="button"
            onClick={() => setVariant(v)}
            className={`px-3 py-1 rounded-lg text-[12px] font-semibold border ${
              variant === v ? 'bg-accent/20 border-accent/40 text-accent' : 'border-border text-muted'
            }`}
          >
            {v}
          </button>
        ))}
      </div>
      <div className="flex-1 min-h-0">
        <ChatEmptyState
          previewVariant={variant}
          onUpload={() => {}}
          onOpenFolder={() => {}}
          onPrompt={() => {}}
          onOpenRecentFolder={() => {}}
        />
      </div>
    </div>
  )
}