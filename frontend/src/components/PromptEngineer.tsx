import { useLayoutEffect, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import Tooltip from '@mui/material/Tooltip'
import { api, ApiError } from '../api/client'
import { useAppStore } from '../stores/appStore'
import { toast } from '../lib/toast'
import type { PastedBlock } from '../lib/pastedBlocks'
import type { AppSettings, SessionFile } from '../types'
import './PromptEngineer.css'

interface Props {
  files: SessionFile[]
  blocks: PastedBlock[]
  uploading: boolean
  draft: string
  setDraft: Dispatch<SetStateAction<string>>
  textarea: RefObject<HTMLTextAreaElement>
  settings: AppSettings | null
  sessionId: string | null
  ensureSession: (beforeActivate: (id: string) => boolean) => Promise<string>
  disabled: boolean
  onUsage: () => void
}

type Revision = { original: string; result: string; expert: string }

export function PromptEngineer({ files, blocks, uploading, draft, setDraft, textarea, settings, sessionId, ensureSession, disabled, onUsage }: Props) {
  const offline = settings?.ollama_enabled || settings?.architect_model?.startsWith('ollama:')
  const claude = settings?.anthropic_api_key_set
  const openai = settings?.openai_api_key_set
  const provider = openai && (!claude || settings?.architect_model?.startsWith('gpt-'))
    ? 'openai' : claude ? 'anthropic' : null
  const model = provider === 'openai' ? 'GPT-6.3 Astra' : 'Claude Fable 5.2'
  const unavailable = offline ? 'Unavailable in Offline Mode.'
    : !provider ? 'Add a Claude or OpenAI key in Settings. Grok alone is not supported.'
    : disabled ? 'Wait for history compaction to finish.'
    : uploading ? 'Wait for uploads to finish.'
    : !draft.trim() ? 'Write a draft first.'
    : Array.from(draft).length > 4000 ? 'Shorten the draft to 4,000 characters or fewer.' : ''
  const uploads = files.filter(f => f.session_id === sessionId && f.origin === 'uploaded' && !f.repo_path && !f.github_meta)
  const items = [
    ...blocks.map((b, i) => ({ key: `paste:${b.id}`, label: `Paste ${i + 1} · ${b.text.length.toLocaleString()} characters`, image: false })),
    ...uploads.map(f => ({ key: f.id, label: f.filename, image: f.file_type === 'image' })),
  ]
  const signature = JSON.stringify([uploads.map(f => [f.id, f.updated_at]), blocks.map(b => b.id)])
  const dialog = useRef<HTMLDialogElement>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [reviewing, setReviewing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState<Revision | null>(null)
  const [partial, setPartial] = useState<Revision | null>(null)
  const [copyLabel, setCopyLabel] = useState('Copy')
  const pending = useRef<AbortController | null>(null)
  const owner = useRef(sessionId)
  const resizeFor = useRef<string | null>(null)

  // A rewrite can create the first session. Only that handoff should survive
  // a session change; a result never follows the user to a different chat.
  useLayoutEffect(() => {
    if (owner.current === sessionId) return
    owner.current = sessionId
    pending.current?.abort()
    pending.current = null
    setBusy(false)
    setError('')
    setRevision(null)
    setPartial(null)
  }, [sessionId])

  // Text edits, voice inserts, sends, navigation, and going offline invalidate late results.
  useLayoutEffect(() => {
    dialog.current?.close()
    setBusy(false)
    setError('')
    setRevision(old => old?.result === draft ? old : null)
    if (!draft.trim()) setPartial(null)
    if (resizeFor.current === draft && textarea.current) {
      const el = textarea.current
      el.style.height = 'auto'
      el.style.height = `${Math.min(el.scrollHeight, parseFloat(getComputedStyle(el).maxHeight))}px`
      el.scrollTop = 0
    }
    resizeFor.current = null
    return () => {
      pending.current?.abort()
      pending.current = null
    }
  }, [draft, provider, offline, disabled, textarea, signature, uploading])

  const pastes = blocks.filter(b => selected.includes(`paste:${b.id}`)).map(b => b.text)
  const invalid = selected.length > 8 || items.filter(i => i.image && selected.includes(i.key)).length > 2
    || pastes.reduce((n, text) => n + text.length, 0) > 64000

  function start() {
    if (unavailable || pending.current) return
    if (!items.length) return void rewrite([], [])
    // Session uploads can predate this draft. Let the user review the exact disclosure.
    setSelected(items.length <= 8 && items.filter(i => i.image).length <= 2 ? items.map(i => i.key) : [])
    dialog.current?.showModal()
  }

  async function rewrite(file_ids: string[], pastes: string[]) {
    if (pending.current || unavailable || !provider) return
    const controller = new AbortController()
    pending.current = controller
    setError('')
    setBusy(true)
    const attached = file_ids.length + pastes.length > 0
    setReviewing(attached)
    // Leave room for the server's terminal event and attachment preparation.
    const timeout = window.setTimeout(() => controller.abort('timeout'), attached ? 30_000 : 12_000)
    let billedSession: string | null = null
    try {
      const id = sessionId || await ensureSession(newId => {
        const state = useAppStore.getState()
        if (!newId || state.activeSessions || controller.signal.aborted || pending.current !== controller) return false
        owner.current = newId
        // Keep the original pasted blocks available for the eventual chat send.
        for (const block of state.pastedBySession.draft ?? []) state.addPastedBlock(newId, block)
        state.clearPastedBlocks('draft')
        return true
      })
      if (controller.signal.aborted) throw controller.signal.reason
      if (!id || pending.current !== controller || useAppStore.getState().activeSessions !== id) return
      billedSession = id
      const response = await api.chat.engineerPrompt({
        draft, provider, session_id: id, ...(attached ? { file_ids, pastes } : {}),
      }, controller.signal, () => { if (pending.current === controller) setReviewing(false) })
      if (pending.current !== controller || textarea.current?.value !== draft) return
      if (response.excerpts) toast.info('Prompt Engineer used excerpts of long attachments, not their full contents.')
      if (!response.prompt) {
        setError(response.reason === 'access' ? 'Check your key and model access in Settings.'
          : response.reason === 'quota' ? 'Provider limit reached. Check your quota or try later.'
          : response.reason === 'timeout' || controller.signal.reason === 'timeout' ? 'Timed out before any text arrived. Your draft is unchanged.'
          : 'No rewrite received. Your draft is unchanged.')
        return
      }
      if (!response.complete || response.prompt.length > Math.max(1400, draft.length + 300)) {
        setCopyLabel('Copy')
        setPartial({ original: draft, result: response.prompt, expert: response.expert })
        return
      }
      if (response.prompt === draft) {
        setError('Already clear. No changes needed.')
        return
      }
      resizeFor.current = response.prompt
      setRevision({ original: draft, result: response.prompt, expert: response.expert })
      setDraft(current => current === draft ? response.prompt : current)
    } catch (e) {
      if (pending.current !== controller) return
      setError(controller.signal.aborted ? (controller.signal.reason === 'timeout' ? 'Rewrite timed out. Your draft is unchanged.' : '')
        : e instanceof ApiError ? e.message : 'Could not rewrite. Your draft is unchanged.')
    } finally {
      window.clearTimeout(timeout)
      // Stopping, editing or sending can interrupt a paid stream before EOF.
      if (billedSession && useAppStore.getState().activeSessions === billedSession) onUsage()
      if (pending.current === controller) {
        pending.current = null
        setBusy(false)
      }
    }
  }

  function cancel() {
    pending.current?.abort('stop')
  }

  const help = busy ? 'Stop and keep any text received. The provider may still charge for work already started.'
    : `Finds the right specialist for your task and rewrites your draft for review. Nothing is sent to chat. ${
      offline || !provider ? '' : `One paid ${model} call using your draft and any attachments you select for this rewrite. No chat history. `
    }${unavailable}`

  if (partial) {
    return (
      <section aria-label="Partial rewrite" className="pe-result min-w-0 basis-full rounded-lg border border-warning/40 bg-surface px-3 py-2 text-xs text-ink">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <strong role="status" className="text-warning">Partial rewrite</strong>
          <span className="truncate text-muted">{partial.expert}</span>
          <button type="button" className="ml-auto p-1 text-muted hover:text-ink" onClick={() => setPartial(null)}>Dismiss</button>
        </div>
        <div className="my-1 max-h-[18vh] select-text overflow-auto whitespace-pre-wrap break-words text-[13px] leading-relaxed">{partial.result}</div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="mr-auto text-muted">Your draft is unchanged.</span>
          <button type="button" className="h-8 px-1 font-semibold text-accent" onClick={async () => {
            try { await navigator.clipboard.writeText(partial.result); setCopyLabel('Copied') }
            catch { setCopyLabel('Select text to copy') }
          }}>{copyLabel}</button>
          <button type="button" disabled={disabled || partial.original !== draft}
            className="h-8 rounded-md border border-accent/40 bg-accent/10 px-2 font-semibold text-accent disabled:opacity-50"
            onClick={() => {
              resizeFor.current = partial.result
              setRevision({ ...partial, expert: 'Partial' })
              setPartial(null)
              setDraft(current => current === partial.original ? partial.result : current)
            }}>Use partial</button>
        </div>
      </section>
    )
  }

  if (revision && revision.result === draft) {
    return (
      <div className="pe-result flex max-w-full items-center gap-2 rounded-lg border border-accent/25 bg-accent/5 px-2 text-xs">
        <span role="status" className="min-w-0 truncate text-ink" title={revision.expert}>
          <span className="text-accent" aria-hidden="true">✓ </span>{revision.expert} · Rewritten
        </span>
        <button type="button" className="h-8 shrink-0 font-semibold text-accent hover:underline" onClick={() => {
          resizeFor.current = revision.original
          setDraft(current => current === revision.result ? revision.original : current)
          setRevision(null)
          textarea.current?.focus()
        }}>Undo</button>
      </div>
    )
  }

  return <>
    <dialog ref={dialog} aria-label="Review attachments" className="m-auto w-[min(92vw,26rem)] rounded-xl border border-border bg-surface p-4 text-sm text-ink shadow-xl backdrop:bg-black/50">
      <h3 className="font-semibold">Review attachments</h3>
      <p className="my-2 text-xs leading-relaxed text-muted">One paid {model} rewrite. Only your draft and checked items go to this model. Chat attachments stay in place.</p>
      <div className="max-h-[36vh] overflow-y-auto rounded-lg border border-border">
        {items.map(item => <label key={item.key} className="flex cursor-pointer items-center gap-2 px-3 py-2 hover:bg-overlay">
          <input type="checkbox" checked={selected.includes(item.key)} onChange={e => setSelected(e.target.checked
            ? [...selected, item.key] : selected.filter(k => k !== item.key))} />
          <span className="min-w-0 break-all text-xs">{item.label}</span>
        </label>)}
      </div>
      <p role="status" className={`my-3 text-xs leading-relaxed ${invalid ? 'text-warning' : 'text-muted'}`}>Up to 8 items, including 2 image previews and 64,000 pasted characters. Uses extracted text and up to 12,000 characters of excerpts. Uncheck sensitive files.</p>
      <div className="flex flex-wrap justify-end gap-3">
        <button type="button" onClick={() => dialog.current?.close()}>Cancel</button>
        <button type="button" disabled={invalid || !!unavailable} className="pe-action disabled:opacity-50" onClick={() => {
          dialog.current?.close()
          void rewrite(uploads.filter(f => selected.includes(f.id)).map(f => f.id), pastes)
        }}>{selected.length ? `Rewrite with ${selected.length}` : 'Rewrite draft only'}</button>
      </div>
    </dialog>
    <Tooltip title={help} describeChild arrow placement="top" enterDelay={200}>
      <button type="button" aria-disabled={!busy && !!unavailable} aria-busy={busy}
        aria-label={busy ? 'Cancel prompt rewrite' : 'Prompt Engineer'}
        className="pe-action" onClick={busy ? cancel : start}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          aria-hidden="true" strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round">
          <path className="pe-stroke" d="M3 7h6M3 12h10M3 17h14" />
          <path className="pe-star" d="M17 2c.6 4.4 1.4 5.4 5 6-3.6.6-4.4 1.6-5 6-.6-4.4-1.4-5.4-5-6 3.6-.6 4.4-1.6 5-6Z" />
        </svg>
        <span>{busy ? reviewing ? 'Reviewing attachments…' : 'Refining…' : 'Prompt Engineer'}</span>
        {busy && <span aria-hidden="true" className="pe-stop">×</span>}
      </button>
    </Tooltip>
    <span role="status" className={error ? 'max-w-full break-words px-1 text-xs text-ink' : 'sr-only'}>
      {busy ? `Rewriting your draft with ${model}` : error}
    </span>
  </>
}
