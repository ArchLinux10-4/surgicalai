import { ArrowDownward } from '@mui/icons-material'

export function ScrollToLatestButton({
  visible,
  streaming,
  onClick,
}: {
  visible: boolean
  streaming: boolean
  onClick: () => void
}) {
  if (!visible) return null
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Jump to latest messages"
      className="absolute bottom-3 left-1/2 z-20 -translate-x-1/2 inline-flex min-h-9 items-center gap-1.5 rounded-full border border-border bg-surface/95 px-3.5 py-1.5 text-[12px] font-medium text-ink shadow-lg shadow-black/20 backdrop-blur animate-fade-in hover:bg-overlay focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
    >
      {streaming && <span className="h-1.5 w-1.5 rounded-full bg-accent motion-safe:animate-pulse" />}
      <ArrowDownward sx={{ fontSize: 14 }} />
      {streaming ? 'Jump to latest' : 'Scroll to bottom'}
    </button>
  )
}