/** Highlight the changed slice of a paired deleted/added line. */

export interface IntraSpan {
  start: number
  end: number
}

export interface IntraHighlight {
  del: IntraSpan[]
  add: IntraSpan[]
}

interface Token {
  text: string
  start: number
  end: number
}

const TOKEN = /[A-Za-z0-9_]+|\s+|[^\s]/g
const TOKEN_CAP = 200

function tokens(line: string): Token[] {
  const out: Token[] = []
  for (const match of line.matchAll(TOKEN)) {
    const text = match[0]
    const start = match.index ?? 0
    out.push({ text, start, end: start + text.length })
  }
  return out
}

function prefixSuffix(del: string, add: string): IntraHighlight {
  let prefix = 0
  const limit = Math.min(del.length, add.length)
  while (prefix < limit && del[prefix] === add[prefix]) prefix += 1
  let suffix = 0
  while (
    suffix < del.length - prefix &&
    suffix < add.length - prefix &&
    del[del.length - 1 - suffix] === add[add.length - 1 - suffix]
  ) suffix += 1
  const delSpan = prefix < del.length - suffix ? [{ start: prefix, end: del.length - suffix }] : []
  const addSpan = prefix < add.length - suffix ? [{ start: prefix, end: add.length - suffix }] : []
  return { del: delSpan, add: addSpan }
}

function lcsMatch(left: Token[], right: Token[]): { left: boolean[]; right: boolean[]; length: number } {
  const n = left.length
  const m = right.length
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = left[i].text === right[j].text
        ? dp[i + 1][j + 1] + 1
        : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const leftHit = new Array(n).fill(false)
  const rightHit = new Array(m).fill(false)
  let i = 0
  let j = 0
  let length = 0
  while (i < n && j < m) {
    if (left[i].text === right[j].text) {
      leftHit[i] = true
      rightHit[j] = true
      length += 1
      i += 1
      j += 1
    } else if (dp[i + 1][j] >= dp[i][j + 1]) i += 1
    else j += 1
  }
  return { left: leftHit, right: rightHit, length }
}

function unmatched(parts: Token[], hit: boolean[]): IntraSpan[] {
  const spans: IntraSpan[] = []
  for (let i = 0; i < parts.length; i++) {
    if (hit[i]) continue
    const part = parts[i]
    const prev = spans[spans.length - 1]
    if (prev && prev.end === part.start) prev.end = part.end
    else spans.push({ start: part.start, end: part.end })
  }
  return spans
}

export function intraLineHighlight(del: string, add: string): IntraHighlight {
  if (del === add) return { del: [], add: [] }
  const left = tokens(del)
  const right = tokens(add)
  if (left.length === 0 || right.length === 0 || left.length > TOKEN_CAP || right.length > TOKEN_CAP) {
    return prefixSuffix(del, add)
  }
  const match = lcsMatch(left, right)
  const overlap = match.length / Math.max(left.length, right.length)
  if (overlap < 0.4) return prefixSuffix(del, add)
  return { del: unmatched(left, match.left), add: unmatched(right, match.right) }
}

/** Pair the i-th deleted row in a change block with the i-th added row. */
export function pairChangeBlocks(rows: { t: string; x: string }[]): Map<number, IntraSpan[]> {
  const out = new Map<number, IntraSpan[]>()
  let i = 0
  while (i < rows.length) {
    if (rows[i].t !== 'del' && rows[i].t !== 'add') { i += 1; continue }
    const start = i
    const dels: number[] = []
    const adds: number[] = []
    while (i < rows.length && (rows[i].t === 'del' || rows[i].t === 'add')) {
      if (rows[i].t === 'del') dels.push(i)
      else adds.push(i)
      i += 1
    }
    const pairs = Math.min(dels.length, adds.length)
    for (let p = 0; p < pairs; p++) {
      const highlight = intraLineHighlight(rows[dels[p]].x, rows[adds[p]].x)
      if (highlight.del.length) out.set(dels[p], highlight.del)
      if (highlight.add.length) out.set(adds[p], highlight.add)
    }
    if (i === start) i += 1
  }
  return out
}
