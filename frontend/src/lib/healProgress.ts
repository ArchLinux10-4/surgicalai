type Frame = Record<string, any>

// A reviewer may announce several blocked symbols in one tick. Only show the
// latest activity, never resurrect an older window when a verdict arrives.
export function recordProgress(frames: Record<string, Frame> = {}, changeId: string, event: Frame, now: number) {
  const previous = frames[changeId]
  const samePhase = previous?.phase === event.phase
  const elapsedMs = Number.isFinite(event.elapsed_s) ? Math.max(0, event.elapsed_s * 1000) : 0
  return {
    ...frames,
    [changeId]: {
      ...event, change_id: changeId,
      at: Math.min(samePhase ? previous?.at ?? now : now, now - elapsedMs),
      updatedAt: now,
      sequence: 1 + Math.max(0, ...Object.values(frames).map(f => f.sequence ?? 0)),
    },
  }
}

export function activeRepair(progress?: Record<string, Frame>, notes?: Record<string, unknown>) {
  let latest: Frame | undefined
  for (const frame of Object.values(progress ?? {})) {
    if (!latest || frame.sequence > latest.sequence) latest = frame
  }
  if (!latest || latest.phase !== 'fixing' || notes?.[latest.change_id]) return null
  return latest
}

function ordinal(value: unknown, total: unknown) {
  const n = Number(value), max = Number(total)
  return Number.isInteger(n) && Number.isInteger(max) && n > 0 && n <= max ? `${n} of ${max}` : ''
}

export function repairLabel(frame: Frame) {
  const position = ordinal(frame.window, frame.windows)
  const round = ordinal(frame.round, frame.rounds)
  const lines = ordinal(frame.start_line, frame.end_line)
  return [position && `Region ${position}`, lines && `L${frame.start_line}–${frame.end_line}`,
    round && `Round ${round}`].filter(Boolean).join(' · ')
}

export function elapsed(now: number, start: number) {
  const seconds = Math.max(0, Math.floor((now - start) / 1000))
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}
