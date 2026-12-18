import type { ChatMessage, SessionFile, SmartResult } from '../types/index.ts'
import { resolveChangeFile } from './fileIdentity.ts'

// This hint controls visibility only. It never determines approved steps.
export function releaseRequest(text: string) {
  // Do not interpret attached code, quoted examples or pasted instructions.
  if (typeof text !== 'string' || text.length > 4000 || /[?`“”"<>]|:\s*\n/.test(text)) return false
  if (/\b(?:no|not|never|without|don.t|avoid|status|explain|how|hypothetical|example|only|instead|unless|if|whether|stop|cancel|simulate|pretend|draft|template|quoted|pasted|instructions)\b/i.test(text)) return false
  return /(?:^|[,;.!\n]|\b(?:and|then)\s+)\s*(?:please\s+)?(?:create|open|submit|raise|make|file|put up|send)\s+(?:and\s+merge\s+)?(?:(?:a|the|this|new|github)\s+){0,3}(?:pr|pull request)(?=\s*(?:$|[,;.!]|(?:and|then|for|from|to|into|with)\b))/i.test(text)
}

export function githubPr(url?: string) {
  return typeof url === 'string' && /^https:\/\/github\.com\/[a-z0-9-]+\/[\w.-]+\/pull\/[1-9]\d*$/i.test(url) ? url : ''
}

type Target = { path: string; ids: string[] }
export function releaseTargets(sid: string, messages: ChatMessage[], files: SessionFile[]) {
  const [ask, answer] = messages.slice(-2)
  if (!ask?.id || !answer?.id || ask.session_id !== sid || answer.session_id !== sid ||
      ask.role !== 'user' || ask._steered || ask._steerStatus || !releaseRequest(ask.content) ||
      answer.role !== 'assistant' || answer._aborted || !answer.surgical_data ||
      !['natural_result', 'surgical_result'].includes(answer.message_type || '')) return
  try {
    const data: SmartResult = JSON.parse(answer.surgical_data)
    if (data.failed_steps?.length || data.skipped_changes?.length || data.new_files?.length || data.recovered || data.plan_review) return
    const targets = new Map<string, Target>()
    const seen = new Set<string>()
    for (const [path, fd] of Object.entries(data.changes_by_file)) {
      const file = resolveChangeFile(files, sid, path, fd)
      if (!file || file.repo_path !== path || file.session_id !== sid || targets.has(file.id) || !fd.changes.length) return
      if (fd.changes.some(c => c.qa_result?.verdict === 'blocked')) return
      const ids = fd.changes.map(c => c.id)
      for (const id of ids) {
        if (typeof id !== 'string' || !id || seen.has(id)) return
        seen.add(id)
      }
      targets.set(file.id, { path, ids })
    }
    if (targets.size) return targets
  } catch { /* Unrecognized proposal: no follow-up. */ }
}

// Live messages carry client-generated IDs. Resolve them to the latest persisted
// pair only when the request, exact paths and every change ID still agree.
export function persistedRelease(sid: string, prompt: string, targets: Map<string, Target>, messages: ChatMessage[], files: SessionFile[]) {
  const saved = releaseTargets(sid, messages, files)
  const [request, answer] = messages.slice(-2)
  if (!saved || request.content !== prompt || saved.size !== targets.size) return
  for (const [id, file] of targets) {
    const match = saved.get(id)
    if (match?.path !== file.path || match.ids.length !== file.ids.length || file.ids.some(change => !match.ids.includes(change))) return
  }
  return { request_id: request.id, answer_id: answer.id, paths: [...targets.values()].map(t => t.path) }
}

type Receipt = { kind: 'save'; id: string; ids: string[]; content: string; disk: boolean }
  | { kind: 'folder'; ids: string[] } | { kind: 'invalidate' }
type Observer = (receipt: Receipt) => void
const observers = new Map<string, Set<Observer>>()
export function watchRelease(sid: string, observer: Observer) {
  const group = observers.get(sid) || new Set<Observer>()
  group.add(observer)
  observers.set(sid, group)
  return () => {
    group.delete(observer)
    if (!group.size) observers.delete(sid)
  }
}

// Snapshot before starting a request: late saves must not enter another turn.
export function receiptFor(sid: string) {
  const snapshot = Array.from(observers.get(sid) || [])
  return (receipt: Receipt) => {
    for (const observer of snapshot) {
      if (observers.get(sid)?.has(observer)) observer(receipt)
    }
  }
}

async function sha(content: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(content))
  return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('')
}

export function reviewTracker(targets: Map<string, Target>) {
  const saved = new Map<string, { hash: string; disk: boolean }>()
  const applied = new Set<string>()
  let invalid = false
  return {
    async record(receipt: Receipt) {
      if (receipt.kind === 'invalidate') invalid = true
      if (receipt.kind === 'save') {
        const target = targets.get(receipt.id)
        if (!target || !receipt.ids.length || receipt.ids.some(id => !target.ids.includes(id) || applied.has(id))) invalid = true
        if (!invalid) {
          for (const id of receipt.ids) applied.add(id)
          saved.set(receipt.id, { hash: await sha(receipt.content), disk: receipt.disk })
        }
      } else if (receipt.kind === 'folder') {
        for (const id of receipt.ids) {
          const file = saved.get(id)
          if (!file) invalid = true
          else file.disk = true
        }
      }
      return !invalid && [...targets].every(([id, t]) => saved.get(id)?.disk && t.ids.every(cid => applied.has(cid)))
    },
    matches(sid: string, files: SessionFile[]) {
      return !invalid && [...targets].every(([id, target]) => {
        const row = resolveChangeFile(files, sid, target.path, {file_id: id})
        const entry = saved.get(id)
        return !!entry?.disk && target.ids.every(cid => applied.has(cid)) && row?.session_id === sid &&
          row.repo_path === target.path && row.disk_state === 'applied' && row.base_sha === entry.hash
      })
    },
  }
}

export function recoveryAction(branch: string, commit: string) {
  return branch && /^[0-9a-f]{40}$/i.test(commit) ? 'check' : 'review'
}

type GitReceipt = {sessionId: string; action?: string; ok: boolean}
export function retainFailedWrite(previous: GitReceipt | null, next: GitReceipt | null) {
  const write = (r: GitReceipt) => ['publish', 'push', 'pr_create', 'pr_merge', 'pr_ready'].includes(r.action || '')
  return !!previous && !!next && previous.sessionId === next.sessionId && !previous.ok && !next.ok && write(previous) && !write(next)
}
