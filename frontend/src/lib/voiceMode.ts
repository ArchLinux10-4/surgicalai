export type VoicePath = 'webspeech' | 'server'

export const MAX_RECORD_MS = 60_000

const MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/mp4',
]

export function chooseVoicePath(opts: {
  packaged: boolean
  hasWebSpeech: boolean
  forceServer: boolean
}): VoicePath {
  if (opts.packaged || opts.forceServer || !opts.hasWebSpeech) {
    return 'server'
  }
  return 'webspeech'
}

export type WebSpeechErrorAction = 'fallback' | 'no-key' | 'normal'

export function afterWebSpeechError(
  err: string,
  hasOpenAiKey: boolean,
): WebSpeechErrorAction {
  if (err === 'network' && hasOpenAiKey) return 'fallback'
  if (err === 'network' && !hasOpenAiKey) return 'no-key'
  return 'normal'
}

export function pickRecorderMime(
  isTypeSupported: (t: string) => boolean,
): string {
  for (const mime of MIME_CANDIDATES) {
    if (isTypeSupported(mime)) return mime
  }
  return ''
}