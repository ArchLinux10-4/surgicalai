/**
 * Time-remaining estimate for the semantic index, from this Mac's own observed speed.
 * Indexing speed depends on the chip, the memory and the folder, so the app measures it
 * instead of promising a number.
 */
export type EtaSample = { t: number; done: number }

const WINDOW_MS = 90_000
const MIN_SPAN_MS = 15_000

/** Append a sample and drop old ones. Progress going backwards (a re-index) starts over. */
export function pushSample(samples: EtaSample[], t: number, done: number): EtaSample[] {
  const last = samples[samples.length - 1]
  const base = last && done < last.done ? [] : samples
  return [...base, { t, done }].filter((s) => t - s.t <= WINDOW_MS)
}

/** Whole minutes left, or null while there is not enough data to say anything honest. */
export function etaMinutes(samples: EtaSample[], remaining: number): number | null {
  if (!(remaining > 0) || samples.length < 2) return null
  const first = samples[0]
  const last = samples[samples.length - 1]
  const spanMs = last.t - first.t
  const progressed = last.done - first.done
  if (spanMs < MIN_SPAN_MS || progressed <= 0) return null
  const perMs = progressed / spanMs
  return Math.max(1, Math.ceil(remaining / perMs / 60_000))
}

export function etaText(minutes: number | null): string {
  if (minutes == null) return ''
  if (minutes <= 1) return 'about a minute left'
  if (minutes < 90) return `about ${minutes} minutes left`
  return `about ${Math.round(minutes / 60)} hours left`
}
