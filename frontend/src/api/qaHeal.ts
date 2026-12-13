// Edit mode ships a provisional card before QA finishes. When QA heals the
// code, the backend sends the final fields on the qa_note (`healed_change`).
// The live card overlays them so Apply and the diff use the healed code, the
// same result `merge_qa_notes` writes to the saved message.
const KEEP = new Set(['id', 'qa_result'])

export function pickHeal(note: any): Record<string, any> | null {
  const heal = note?.healed_change
  if (!heal || typeof heal !== 'object') return null
  return typeof heal.new_code === 'string' ? heal : null
}

export function applyQaHeal<T extends Record<string, any>>(change: T, heal?: Record<string, any> | null): T {
  if (!heal) return change
  const out: Record<string, any> = { ...change }
  for (const [key, value] of Object.entries(heal)) {
    if (!KEEP.has(key) && value !== undefined) out[key] = value
  }
  return out as T
}
