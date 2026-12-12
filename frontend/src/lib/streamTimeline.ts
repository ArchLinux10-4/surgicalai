/**
 * Live-only chronological stream segments for the plan agent pane.
 *
 * Recorded at the existing handler boundaries (tool start, live-edit open,
 * build-card create, thinking start/delta/end, first token of a text run).
 * Not persisted. After reload, saved messages still have one thinking blob
 * and a tool list — they cannot reconstruct this interleaving.
 *
 * Text segments store a start offset into the session streaming message.
 * The slice runs until the next text segment, or the end of the message.
 */

export type TimelineSegment =
  | { kind: 'thinking'; id: string; text: string; startedAt: number; endedAt: number | null }
  | { kind: 'tool'; id: string; at: number }
  | { kind: 'edit'; id: string; at: number }
  | { kind: 'build_card'; id: string; at: number }
  | { kind: 'text'; id: string; from: number; at: number }

function pushId(
  segments: TimelineSegment[],
  kind: 'tool' | 'edit' | 'build_card',
  id: string,
  at: number,
): TimelineSegment[] {
  if (!id) return segments
  if (segments.some((seg) => seg.kind === kind && seg.id === id)) return segments
  return [...segments, { kind, id, at }]
}

export function appendTool(segments: TimelineSegment[], id: string, at: number): TimelineSegment[] {
  return pushId(segments, 'tool', id, at)
}

export function appendEdit(segments: TimelineSegment[], id: string, at: number): TimelineSegment[] {
  return pushId(segments, 'edit', id, at)
}

export function appendBuildCard(segments: TimelineSegment[], id: string, at: number): TimelineSegment[] {
  return pushId(segments, 'build_card', id, at)
}

function closeOpenThinking(segments: TimelineSegment[], at: number): TimelineSegment[] {
  const index = [...segments].reverse().findIndex((seg) => seg.kind === 'thinking' && seg.endedAt == null)
  if (index < 0) return segments
  const atIndex = segments.length - 1 - index
  const current = segments[atIndex]
  if (current.kind !== 'thinking') return segments
  const next = segments.slice()
  next[atIndex] = { ...current, endedAt: at }
  return next
}

export function noteThinking(
  segments: TimelineSegment[],
  phase: 'start' | 'delta' | 'end',
  delta: string,
  at: number,
): TimelineSegment[] {
  if (phase === 'start') {
    const closed = closeOpenThinking(segments, at)
    return [...closed, {
      kind: 'thinking',
      id: `thinking-${closed.length}`,
      text: '',
      startedAt: at,
      endedAt: null,
    }]
  }
  const index = [...segments].reverse().findIndex((seg) => seg.kind === 'thinking' && seg.endedAt == null)
  if (index < 0) return segments
  const atIndex = segments.length - 1 - index
  const current = segments[atIndex]
  if (current.kind !== 'thinking') return segments
  if (phase === 'end') {
    const next = segments.slice()
    next[atIndex] = { ...current, endedAt: at }
    return next
  }
  if (!delta) return segments
  const next = segments.slice()
  next[atIndex] = { ...current, text: current.text + delta }
  return next
}

/** Open a text segment at `from` unless the live segment is already text. */
export function noteText(segments: TimelineSegment[], from: number, at: number): TimelineSegment[] {
  const last = segments[segments.length - 1]
  if (last?.kind === 'text') return segments
  const start = Math.max(0, from)
  return [...segments, { kind: 'text', id: `text-${segments.length}`, from: start, at }]
}

export function textRange(segments: TimelineSegment[], index: number, messageLength: number): { from: number; to: number } {
  const seg = segments[index]
  if (!seg || seg.kind !== 'text') return { from: 0, to: 0 }
  let to = messageLength
  for (let i = index + 1; i < segments.length; i++) {
    const next = segments[i]
    if (next.kind === 'text') {
      to = next.from
      break
    }
  }
  return { from: seg.from, to: Math.max(seg.from, to) }
}
