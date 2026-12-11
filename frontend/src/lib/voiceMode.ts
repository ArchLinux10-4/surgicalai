export type VoicePath = 'webspeech' | 'server'

export const MAX_RECORD_MS = 60_000
export const MIN_AUDIO_BYTES = 1000
export const SILENT_PEAK_THRESHOLD = 0.0005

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

export type RecordingClass = 'empty' | 'silent' | 'ok'

export function classifyRecording(opts: {
  bytes: number
  peak: number
}): RecordingClass {
  if (opts.bytes < MIN_AUDIO_BYTES) return 'empty'
  if (opts.peak < SILENT_PEAK_THRESHOLD) return 'silent'
  return 'ok'
}