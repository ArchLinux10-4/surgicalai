/** Model fields used for picker search. Matches AvailableModel. */
export interface ModelSearchRow {
  id: string
  name: string
  description?: string
}

function normalize(s: string): string {
  return s.toLowerCase().replace(/[\s\-._]/g, '')
}

function tightSubsequence(hay: string, needle: string): boolean {
  if (needle.length < 3) return false
  const h = normalize(hay)
  const n = normalize(needle)
  if (!n) return false
  let hi = 0
  let start = -1
  let end = -1
  for (let ni = 0; ni < n.length; ni++) {
    const ch = n[ni]
  found:
    while (hi < h.length) {
      if (h[hi] === ch) {
        if (start < 0) start = hi
        end = hi
        hi++
        break found
      }
      hi++
    }
    if (hi > h.length) return false
    if (hi === h.length && n[ni] !== ch && ni < n.length - 1) return false
  }
  if (start < 0 || end < start) return false
  return end - start + 1 <= n.length + 2
}

function scoreField(field: string, q: string): number | null {
  const f = normalize(field)
  if (!f) return null
  if (f === q) return 0
  if (f.startsWith(q)) return 1
  if (f.includes(q)) return 2
  if (tightSubsequence(field, q)) return 3
  return null
}

function scoreModel(m: ModelSearchRow, q: string): number | null {
  const id = scoreField(m.id, q)
  const name = scoreField(m.name, q)
  let desc: number | null = null
  if (q.length >= 3) {
    const descNorm = normalize(m.description ?? '')
    if (descNorm.includes(q)) desc = 4
  }
  const best = [id, name, desc].filter((x): x is number => x !== null)
  return best.length ? Math.min(...best) : null
}

export type ScoredModel<T extends ModelSearchRow> = { model: T; score: number; index: number }

/** Filter architect models for the inline picker. Empty query preserves order. */
export function filterModels<T extends ModelSearchRow>(models: T[], query: string): T[] {
  const q = normalize((query || '').trim())
  if (!q) return models
  const ranked: ScoredModel<T>[] = []
  for (let index = 0; index < models.length; index++) {
    const model = models[index]
    const score = scoreModel(model, q)
    if (score !== null) ranked.push({ model, score, index })
  }
  ranked.sort((a, b) => a.score - b.score || a.index - b.index)
  return ranked.map((r) => r.model)
}