/** Rules for the local project preview. No store or API imports: Node tests load this file. */

export type PreviewDiskState = import('../types/index.ts').FolderState | '' | null

export interface UnsavedPreviewFile {
  id: string
  filename: string
  repo_path: string
  disk_state: string
}

export interface ProjectPreviewStatus {
  available: boolean
  reason: string | null
  message: string
  state: string
  need_confirm: boolean
  install_command: string | null
  dev_command: string | null
  project_dir: string | null
  package_manager: string | null
  disk_state: PreviewDiskState
  url: string | null
  process_id: string | null
  started_at: number | null
  auto_apply: boolean
  unsaved_total: number
  unsaved_files: UnsavedPreviewFile[]
  restart_hint: 'deps' | 'config' | null
  log_tail: string
}

export function shouldOfferProjectPreview(input: {
  hosted: boolean
  mobile: boolean
  isHtml: boolean
  sessionId?: string | null
  fileId?: string | null
  repoPath?: string | null
}): boolean {
  if (input.hosted || input.mobile || input.isHtml) return false
  if (!input.sessionId || !input.fileId || !input.repoPath) return false
  return true
}

export function isEmphasized(input: {
  unresolvedCount?: number
  sandpackError?: string | null
  bundlerError?: string | null
}): boolean {
  return (input.unresolvedCount || 0) > 0 || !!input.sandpackError || !!input.bundlerError
}

/** Card poll. Null means stop. */
export function pollDelayMs(state: string | null | undefined): number | null {
  if (state === 'installing' || state === 'starting') return 2000
  return null
}

/** Composer chip and Browser banner. Running keeps polling so unsaved edits show up. */
export function chipPollDelayMs(state: string | null | undefined): number | null {
  if (state === 'installing' || state === 'starting') return 2000
  if (state === 'running') return 5000
  return null
}

export function diskNotice(diskState: string | null | undefined, previewIsUnsaved: boolean): string | null {
  if (diskState === 'outdated') return 'Preview uses the folder version. The chat copy is out of date.'
  if (diskState === 'removed') return 'This file was removed from the folder. The chat still has a copy.'
  if (diskState === 'unavailable') return 'Cannot verify the folder version.'
  if (diskState === 'pending') {
    return 'Project preview shows files saved in your folder. This file has unsaved changes.'
  }
  if (diskState === 'conflict') {
    return 'Project preview shows files saved in your folder. This file changed on disk.'
  }
  if (diskState === 'missing') {
    return 'Project preview shows files saved in your folder. This file is missing from the folder.'
  }
  return previewIsUnsaved ? 'Project preview shows files saved in your folder. This file has unsaved changes.' : null
}

export function buttonLabel(state: string | null | undefined): string {
  if (state === 'installing') return 'Installing dependencies...'
  if (state === 'starting') return 'Starting dev server...'
  if (state === 'running') return 'Open in Browser'
  return 'Run dev server'
}

export function commandLine(status: Pick<ProjectPreviewStatus, 'dev_command' | 'project_dir'> | null): string {
  if (!status?.dev_command) return ''
  return status.project_dir ? `${status.dev_command} in ${status.project_dir}/` : status.dev_command
}

export function statusLine(status: ProjectPreviewStatus | null): string {
  if (!status) return ''
  if (!status.available && status.message) return status.message
  if (status.state === 'installing') return 'Installing dependencies...'
  if (status.state === 'starting') return 'Starting dev server...'
  if (status.state === 'running' && status.url) return `Running at ${status.url}`
  if (status.state === 'failed') return status.message || 'The dev server failed.'
  if (status.state === 'stopped') return 'Dev server stopped.'
  return commandLine(status)
}

/** A failed or empty poll must not replace a server we already know is running. */
export function mergeStartResult(
  prev: ProjectPreviewStatus | null,
  next: ProjectPreviewStatus | null,
): ProjectPreviewStatus | null {
  if (!next) return prev
  if (!prev) return next
  const live = prev.state === 'running' || prev.state === 'installing' || prev.state === 'starting'
  const wiped = next.state === 'idle' && !next.need_confirm && !next.url && !!prev.url
  if (live && wiped) return prev
  return next
}

export function hostPort(url: string | null | undefined): string {
  if (!url) return ''
  try {
    return new URL(url).host
  } catch {
    return ''
  }
}

/** `startedAt` and `now` are epoch seconds. */
export function uptimeLabel(startedAt: number | null | undefined, now: number): string {
  if (!startedAt) return ''
  const seconds = Math.max(0, Math.floor(now - startedAt))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  return `${hours}h ${minutes % 60}m`
}

export function unsavedCopy(total: number, autoApply: boolean): string | null {
  if (autoApply && total <= 0) return 'Auto-apply on'
  if (total <= 0) return null
  if (total === 1) return '1 edit is not saved to your folder.'
  return `${total} edits are not saved to your folder.`
}

export function restartCopy(hint: string | null | undefined): string | null {
  if (hint === 'deps') return 'Dependencies changed. Reinstall and restart.'
  if (hint === 'config') return 'Config changed. Restart if the preview looks wrong.'
  return null
}

export interface ChipWarning {
  id: string
  text: string
  action?: 'save' | 'reinstall' | 'restart'
}

export interface ChipModel {
  visible: boolean
  tone: 'ok' | 'busy' | 'warn' | 'fail'
  label: string
  sublabel: string
  warnings: ChipWarning[]
  lifetime: string
}

const HIDDEN_CHIP: ChipModel = {
  visible: false,
  tone: 'ok',
  label: '',
  sublabel: '',
  warnings: [],
  lifetime: '',
}

export function chipModel(status: ProjectPreviewStatus | null, now = Date.now() / 1000): ChipModel {
  if (!status) return HIDDEN_CHIP
  const state = status.state
  if (state !== 'installing' && state !== 'starting' && state !== 'running' && state !== 'failed') {
    return HIDDEN_CHIP
  }
  const warnings: ChipWarning[] = []
  const unsaved = unsavedCopy(status.unsaved_total || 0, !!status.auto_apply)
  if (unsaved && (status.unsaved_total || 0) > 0) {
    warnings.push({ id: 'unsaved', text: unsaved, action: 'save' })
  } else if (unsaved) {
    warnings.push({ id: 'auto', text: unsaved })
  }
  const hintText = restartCopy(status.restart_hint)
  if (status.restart_hint === 'deps' && hintText) warnings.push({ id: 'deps', text: hintText, action: 'reinstall' })
  if (status.restart_hint === 'config' && hintText) warnings.push({ id: 'config', text: hintText, action: 'restart' })
  if (state === 'failed' && (status.message || status.reason)) {
    warnings.push({ id: 'failed', text: status.message || 'The dev server failed.' })
  }
  let label = 'Dev server'
  let tone: ChipModel['tone'] = 'ok'
  if (state === 'installing') {
    label = 'Installing...'
    tone = 'busy'
  } else if (state === 'starting') {
    label = 'Starting...'
    tone = 'busy'
  } else if (state === 'failed') {
    label = 'Dev server failed'
    tone = 'fail'
  } else if (warnings.some((item) => item.id === 'unsaved' || item.id === 'deps')) {
    tone = 'warn'
  }
  const port = hostPort(status.url)
  const up = state === 'running' ? uptimeLabel(status.started_at, now) : ''
  return {
    visible: true,
    tone,
    label,
    sublabel: [port, up].filter(Boolean).join(' · ') || commandLine(status),
    warnings,
    lifetime: 'Stops when you quit SurgicalAI, close this chat, or press Stop.',
  }
}

/** 400ms when the Browser is showing the dev server, so the file watcher can catch up. */
export function reloadDelayMs(displayUrl: string | null | undefined, previewUrl: string | null | undefined): number {
  if (!displayUrl || !previewUrl) return 0
  try {
    if (new URL(displayUrl).origin === new URL(previewUrl).origin) return 400
  } catch {
    return 0
  }
  return 0
}

/** One reload per burst. `pending` is true while a delayed reload is already scheduled. */
export function coalesceReload(pending: boolean, delayMs: number): { fire: boolean; delayMs: number } {
  if (pending) return { fire: false, delayMs }
  return { fire: true, delayMs }
}
