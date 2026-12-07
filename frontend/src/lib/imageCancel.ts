export const isAbortError = (e: unknown): boolean =>
  (e as { name?: string })?.name === 'AbortError'

export interface CancelResultLike {
  found?: boolean
  confirmed?: boolean
  mode?: string
}

export function cancelNotice(r: CancelResultLike | null): string {
  if (!r) {
    return 'Cancel sent, but the server did not answer. Check your OpenAI usage page to be sure nothing is still running.'
  }
  if (!r.found) {
    return 'That generation had already finished.'
  }
  if (r.confirmed) {
    return 'Cancelled. OpenAI confirmed the job was stopped.'
  }
  if (r.mode === 'background') {
    return 'Cancel sent. OpenAI has not confirmed it yet; check your usage page if you are unsure.'
  }
  return 'Stopped waiting, but this request could not be cancelled on OpenAI and may still finish and be billed.'
}