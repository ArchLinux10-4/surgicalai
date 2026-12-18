import type { Note } from '../lib/workNotes'

/** Remain in normal chat flow. No focus, scroll, timer or network side effects. */
export function WorkNotes({ notes, live = false, waiting = false }: {
  notes: Note[]; live?: boolean; waiting?: boolean
}) {
  const current = live && !waiting ? notes[notes.length - 1] : undefined
  const earlier = current ? notes.slice(0, -1) : notes
  return <>
    {earlier.length > 0 && (live ? (
      <details className="mb-2 text-[12px] text-muted">
        <summary className="cursor-pointer hover:text-ink focus-visible:ring-2 focus-visible:ring-accent/50 rounded w-fit">
          {earlier.length} {current ? 'earlier ' : ''}update{earlier.length === 1 ? '' : 's'}
        </summary>
        <NoteList notes={earlier} />
      </details>
    ) : <NoteList notes={earlier} />)}
    {live && <div role="status" aria-atomic="true">
      {current && <p key={current.id} className="mb-3 border-l-2 border-accent/60 pl-3 text-[14px] leading-[1.6] text-ink [overflow-wrap:anywhere] motion-safe:animate-[toolRowIn_180ms_ease-out]">{current.text}</p>}
    </div>}
  </>
}

function NoteList({ notes }: { notes: Note[] }) {
  return <ol aria-label="Work updates" className="my-2 ml-3 mr-2 space-y-2 border-l border-border pl-3 text-[13px] leading-relaxed text-ink/85 [overflow-wrap:anywhere]">
    {notes.map(note => <li key={note.id}>{note.text}</li>)}
  </ol>
}
