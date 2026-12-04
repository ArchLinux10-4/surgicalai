function extOf(filename: string): string {
  const base = filename.split(/[/\\]/).pop() || filename
  const dot = base.lastIndexOf('.')
  return dot >= 0 ? base.slice(dot + 1).toLowerCase() : ''
}

export function FileGlyph({ filename }: { filename: string }) {
  const ext = extOf(filename)
  const tone = ext === 'py' ? 'text-orange' : ext === 'css' || ext === 'scss' ? 'text-purple' : 'text-accent'
  return (
    <svg viewBox="0 0 16 16" className={`h-3.5 w-3.5 shrink-0 ${tone}`} aria-hidden>
      {ext === 'jsx' || ext === 'tsx' ? (
        <>
          <circle cx="8" cy="8" r="2.2" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <ellipse cx="8" cy="8" rx="6" ry="2.4" fill="none" stroke="currentColor" strokeWidth="1" />
          <ellipse cx="8" cy="8" rx="6" ry="2.4" transform="rotate(60 8 8)" fill="none" stroke="currentColor" strokeWidth="1" />
        </>
      ) : (
        <>
          <path d="M4 1.5h5L13 5.5V14a.5.5 0 0 1-.5.5h-8A.5.5 0 0 1 4 14Z" fill="none" stroke="currentColor" strokeWidth="1.2" />
          <path d="M9 1.5V5.5H13" fill="none" stroke="currentColor" strokeWidth="1.2" />
        </>
      )}
    </svg>
  )
}

export function middleTruncate(filename: string, max = 32): string {
  const base = filename.split(/[/\\]/).pop() || filename
  if (base.length <= max) return base
  const head = Math.ceil((max - 1) / 2)
  const tail = Math.floor((max - 1) / 2)
  return `${base.slice(0, head)}…${base.slice(base.length - tail)}`
}
