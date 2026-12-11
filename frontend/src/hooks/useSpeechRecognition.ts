/**
 * Speech-to-text: Web Speech API where it works, else MediaRecorder + server Whisper.
 */
import { useState, useEffect, useRef, useCallback } from 'react'
import {
  afterWebSpeechError,
  chooseVoicePath,
  classifyRecording,
  MAX_RECORD_MS,
  pickRecorderMime,
} from '../lib/voiceMode'
import { transcribeAudio } from '../lib/voiceTranscribe'
import {
  createBrowserMeter,
  startVoiceRecorder,
  type VoiceRecorderHandle,
} from '../lib/voiceRecorder'

export type SpeechState = 'idle' | 'listening' | 'processing'

export interface UseSpeechRecognitionReturn {
  isSupported: boolean
  state: SpeechState
  interimTranscript: string
  startListening: () => void
  stopListening: () => void
  errorMessage: string
}

export interface UseSpeechRecognitionOptions {
  hasOpenAiKey?: boolean
}

function getSRClass(): any {
  if (typeof window === 'undefined') return null
  return (window as any).SpeechRecognition ||
         (window as any).webkitSpeechRecognition ||
         null
}

function hasRecorderSupport(): boolean {
  return typeof MediaRecorder !== 'undefined'
    && typeof navigator !== 'undefined'
    && !!navigator.mediaDevices?.getUserMedia
}

function isPackagedDesktop(): boolean {
  try {
    return !!(globalThis as { surgicalDesktop?: { isPackaged?: boolean } }).surgicalDesktop?.isPackaged
  } catch {
    return false
  }
}

function forceServerVoice(): boolean {
  try {
    return localStorage.getItem('surgicalai-voice-force-server') === '1'
  } catch {
    return false
  }
}

const MIC_SETTINGS_MSG =
  'Microphone access is off for SurgicalAI. Turn it on in System Settings -> Privacy & Security -> Microphone.'

function webSpeechErrorMessage(err: string, packaged: boolean): string {
  if (err === 'service-not-allowed') {
    return 'Voice input not supported on this device.'
  }
  if (err === 'not-allowed') {
    return packaged
      ? 'Mic access denied. Allow SurgicalAI in System Settings → Privacy & Security → Microphone.'
      : 'Mic access denied — allow it in browser settings.'
  }
  if (err === 'no-speech') return 'No speech detected. Tap and try again.'
  if (err === 'audio-capture') return 'No microphone found.'
  if (err === 'aborted') return ''
  return ''
}

async function ensureDesktopMicAccess(): Promise<boolean> {
  if (!isPackagedDesktop()) return true
  const ensure = (
    globalThis as {
      surgicalDesktop?: {
        ensureMicAccess?: () => Promise<'granted' | 'denied' | 'restricted' | 'not-determined'>
      }
    }
  ).surgicalDesktop?.ensureMicAccess
  if (!ensure) return true
  const status = await ensure()
  return status === 'granted'
}

export function useSpeechRecognition(
  onTranscript: (text: string) => void,
  opts?: UseSpeechRecognitionOptions,
): UseSpeechRecognitionReturn {
  const SRClass = useRef<any>(getSRClass())
  const hasWebSpeech = SRClass.current !== null
  const hasOpenAiKey = !!opts?.hasOpenAiKey
  const isSupported = hasWebSpeech || (hasRecorderSupport() && hasOpenAiKey)

  const [state, setState] = useState<SpeechState>('idle')
  const [interim, setInterim] = useState('')
  const [errorMsg, setErrorMsg] = useState('')
  const recRef = useRef<any>(null)
  const cbRef = useRef(onTranscript)
  const optsRef = useRef(opts)
  const recorderSessionRef = useRef<VoiceRecorderHandle | null>(null)
  const fallbackUsedRef = useRef(false)
  const stoppingRef = useRef(false)
  const endRecordingRef = useRef<() => void>(() => {})

  useEffect(() => { cbRef.current = onTranscript }, [onTranscript])
  useEffect(() => { optsRef.current = opts }, [opts])

  const finishServerRecording = useCallback(async (session: VoiceRecorderHandle) => {
    setState('processing')
    try {
      const { blob, bytes, peak } = await session.stop()
      if (typeof console !== 'undefined' && console.debug) {
        console.debug('[voice] recording peak', peak, 'bytes', bytes)
      }
      const kind = classifyRecording({ bytes, peak })
      if (kind === 'empty') {
        setErrorMsg('Recording was empty. Try again.')
        setState('idle')
        return
      }
      if (kind === 'silent') {
        setErrorMsg(
          'The microphone is silent. Check the selected input device and that the mic is not muted.',
        )
        setState('idle')
        return
      }
      const text = (await transcribeAudio(blob)).trim()
      if (!text) {
        setErrorMsg('No speech detected. Tap and try again.')
        setState('idle')
        return
      }
      cbRef.current(text)
      setTimeout(() => setState('idle'), 300)
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : 'Voice transcription failed.')
      setState('idle')
    } finally {
      stoppingRef.current = false
    }
  }, [])

  const startRecording = useCallback(async () => {
    if (!hasRecorderSupport()) {
      setErrorMsg('Voice recording is not available in this browser.')
      return
    }
    setErrorMsg('')
    setInterim('')
    try {
      const allowed = await ensureDesktopMicAccess()
      if (!allowed) {
        setErrorMsg(MIC_SETTINGS_MSG)
        setState('idle')
        return
      }
      const mime = pickRecorderMime(MediaRecorder.isTypeSupported.bind(MediaRecorder))
      const session = await startVoiceRecorder({
        getUserMedia: (c) => navigator.mediaDevices.getUserMedia(c),
        RecorderCtor: MediaRecorder,
        mime,
        maxMs: MAX_RECORD_MS,
        createMeter: createBrowserMeter,
        onListening: () => setState('listening'),
        // Time limit reached: keep the audio, transcribe it, and return to idle
        // so the user can tap the mic again to append more.
        onMaxDuration: () => endRecordingRef.current(),
      })
      recorderSessionRef.current = session
    } catch (e) {
      const name = e instanceof Error ? e.name : ''
      if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
        setErrorMsg(
          isPackagedDesktop()
            ? 'Mic access denied. Allow SurgicalAI in System Settings → Privacy & Security → Microphone.'
            : 'Mic access denied — allow it in browser settings.',
        )
      } else if (name === 'NotFoundError') {
        setErrorMsg('No microphone found.')
      } else {
        setErrorMsg('Could not open the microphone.')
      }
      setState('idle')
      recorderSessionRef.current?.cancel()
      recorderSessionRef.current = null
    }
  }, [])

  const startWebSpeech = useCallback(() => {
    if (!SRClass.current) return

    const prev = recRef.current
    if (prev) {
      try { prev.abort() } catch { /* */ }
      recRef.current = null
    }

    setErrorMsg('')
    setInterim('')
    fallbackUsedRef.current = false

    const rec = new SRClass.current()
    rec.continuous = false
    rec.interimResults = true
    rec.lang = 'en-US'
    rec.maxAlternatives = 1

    rec.onstart = () => setState('listening')

    rec.onresult = (event: any) => {
      let interimText = ''
      let finalText = ''
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const t = event.results[i][0].transcript
        if (event.results[i].isFinal) finalText += t
        else interimText += t
      }
      setInterim(interimText)
      if (finalText.trim()) {
        setState('processing')
        setInterim('')
        cbRef.current(finalText.trim())
        setTimeout(() => setState('idle'), 300)
      }
    }

    rec.onerror = (event: any) => {
      const err = event.error as string
      const action = afterWebSpeechError(err, !!optsRef.current?.hasOpenAiKey)
      if (action === 'fallback' && !fallbackUsedRef.current) {
        fallbackUsedRef.current = true
        recRef.current = null
        void startRecording()
        return
      }
      if (action === 'no-key') {
        setErrorMsg(
          'Speech service unreachable. Add an OpenAI API key in Settings to enable built-in voice.',
        )
      } else {
        const msg = webSpeechErrorMessage(err, isPackagedDesktop())
        if (msg) setErrorMsg(msg)
      }
      setState('idle')
      setInterim('')
      recRef.current = null
    }

    rec.onend = () => {
      setState((prev) => (prev === 'processing' ? prev : 'idle'))
      setInterim('')
      recRef.current = null
    }

    recRef.current = rec
    try {
      rec.start()
    } catch {
      setTimeout(() => {
        try {
          const rec2 = new SRClass.current()
          rec2.continuous = false
          rec2.interimResults = true
          rec2.lang = 'en-US'
          rec2.onresult = rec.onresult
          rec2.onerror = rec.onerror
          rec2.onend = rec.onend
          rec2.onstart = rec.onstart
          recRef.current = rec2
          rec2.start()
        } catch {
          setState('idle')
        }
      }, 250)
    }
  }, [startRecording])

  const startListening = useCallback(() => {
    const path = chooseVoicePath({
      packaged: isPackagedDesktop(),
      hasWebSpeech,
      forceServer: forceServerVoice(),
    })
    if (path === 'server') {
      void startRecording()
    } else {
      startWebSpeech()
    }
  }, [hasWebSpeech, startRecording, startWebSpeech])

  const stopListening = useCallback(() => {
    const session = recorderSessionRef.current
    if (session && !stoppingRef.current) {
      stoppingRef.current = true
      recorderSessionRef.current = null
      void finishServerRecording(session)
      return
    }
    const rec = recRef.current
    if (rec) {
      try { rec.stop() } catch { /* */ }
      recRef.current = null
    }
    setState('idle')
    setInterim('')
  }, [finishServerRecording])

  useEffect(() => { endRecordingRef.current = stopListening }, [stopListening])

  useEffect(() => () => {
    const rec = recRef.current
    if (rec) { try { rec.abort() } catch { /* */ } }
    recorderSessionRef.current?.cancel()
    recorderSessionRef.current = null
  }, [])

  useEffect(() => {
    if (!errorMsg) return
    const t = setTimeout(() => setErrorMsg(''), 5000)
    return () => clearTimeout(t)
  }, [errorMsg])

  return {
    isSupported,
    state,
    interimTranscript: interim,
    startListening,
    stopListening,
    errorMessage: errorMsg,
  }
}