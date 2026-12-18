import type { ToolRow } from '../types/index.ts'
import type { BuildRun } from '../buildux/types.ts'

/** Optional, public, plain text. Never use command output or thinking as a note. */
export function readNote(value: unknown, inReply: unknown) {
  if (typeof value !== 'string' || value.length > 440 || !value.trim() || Array.from(value).length > 220 ||
      /[<>`{}\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069]|:\/\/|\]\(/.test(value)) return {}
  return { publicUpdate: value, inReply: inReply === true }
}

export type Note = { id: string; text: string }

/** An ordered plan, not a prediction about what the model will do. */
export function nextInPlan(run: BuildRun) {
  if (!run.hasBuildSteps || run.status !== 'working') return ''
  const index = run.steps.findIndex(step => step.status === 'running')
  if (index < 0 || run.steps.some((step, i) => i !== index && step.status === 'running')) return ''
  const next = run.steps[index + 1]
  return next?.status === 'pending' ? next.label : ''
}

/** Pure display projection. Never edit the stream, history, plan parser, or copy source.
 * Some loops stream the introduction, some buffer it. Move only an exact, complete
 * leading line backed by a real tool row. Never search/replace text inside the answer.
 */
export function workView(rows: ToolRow[] | undefined, content = '', live = false) {
  const notes: Note[] = []
  let body = typeof content === 'string' ? content : ''
  const original = body
  for (const row of rows || []) {
    const text = row.publicUpdate
    if (!text) continue
    if (row.inReply) {
      const start = body.trimStart()
      const line = 'Update: ' + text
      if (start.startsWith(line) && /^(?:[ \t]*\r?\n|[ \t]*$)/.test(start.slice(line.length))) {
        body = start.slice(line.length).replace(/^[ \t]*(?:\r?\n)+/, '')
      } else if (!live || !row.taskId || content) {
        // Incomplete snapshot, interleaved prose or older capped trail: keep the original.
        continue
      }
    }
    if (notes[notes.length - 1]?.text !== text) notes.push({ id: row.id, text })
  }
  // Never collapse the only visible output of an interrupted turn into history.
  if (!live && !body.trim() && original.trim()) return { body: original, notes: notes.filter(n => !rows?.some(r => r.id === n.id && r.inReply)) }
  return { body, notes }
}

export function openingStatus(mode?: string) {
  switch (mode) {
    case 'plan': return 'Preparing your plan'
    case 'agent': return 'Reviewing the task'
    case 'edit': return 'Reviewing your request'
    default: return 'Request received'
  }
}
