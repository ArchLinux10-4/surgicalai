/** Injectable MediaRecorder session; builds the blob before releasing tracks. */

export type MeterHandle = {
  peak: () => number
  close: () => void
}

export type VoiceRecording = { blob: Blob; bytes: number; peak: number }

export type VoiceRecorderHandle = {
  /** Resolves with the recording. Safe to call after an auto-stop; the result is kept. */
  stop: () => Promise<VoiceRecording>
  cancel: () => void
}

export type StartVoiceRecorderOpts = {
  getUserMedia: (c: MediaStreamConstraints) => Promise<MediaStream>
  RecorderCtor: typeof MediaRecorder
  mime: string
  maxMs: number
  createMeter: (stream: MediaStream) => MeterHandle
  onListening?: () => void
  /**
   * Fired after the max duration stopped the recorder. The audio is kept;
   * call handle.stop() to get it (it resolves immediately).
   */
  onMaxDuration?: () => void
}

export function createBrowserMeter(stream: MediaStream): MeterHandle {
  const ctx = new AudioContext()
  const analyser = ctx.createAnalyser()
  const source = ctx.createMediaStreamSource(stream)
  source.connect(analyser)
  const buf = new Float32Array(analyser.fftSize)
  let maxPeak = 0

  const sample = () => {
    analyser.getFloatTimeDomainData(buf)
    for (let i = 0; i < buf.length; i++) {
      const v = Math.abs(buf[i])
      if (v > maxPeak) maxPeak = v
    }
  }

  const interval = setInterval(sample, 100)

  return {
    peak: () => {
      sample()
      return maxPeak
    },
    close: () => {
      clearInterval(interval)
      source.disconnect()
      void ctx.close()
    },
  }
}

export async function startVoiceRecorder(
  opts: StartVoiceRecorderOpts,
): Promise<VoiceRecorderHandle> {
  const stream = await opts.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true },
  })
  const meter = opts.createMeter(stream)
  const chunks: BlobPart[] = []
  let cancelled = false
  let timer: ReturnType<typeof setTimeout> | null = null

  const recorder = new opts.RecorderCtor(
    stream,
    opts.mime ? { mimeType: opts.mime } : undefined,
  )
  const mimeType = recorder.mimeType || opts.mime || 'audio/webm'

  const releaseTracks = () => {
    stream.getTracks().forEach((t) => t.stop())
    meter.close()
  }

  let resolveDone!: (v: VoiceRecording) => void
  let rejectDone!: (e: unknown) => void
  const done = new Promise<VoiceRecording>((resolve, reject) => {
    resolveDone = resolve
    rejectDone = reject
  })
  // A cancelled or failed session never has a consumer; avoid unhandled rejections.
  done.catch(() => {})

  recorder.ondataavailable = (e: BlobEvent) => {
    if (e.data.size > 0) chunks.push(e.data)
  }

  recorder.onstart = () => {
    opts.onListening?.()
  }

  recorder.onerror = () => {
    if (timer) clearTimeout(timer)
    releaseTracks()
    rejectDone(new Error('Recording failed'))
  }

  recorder.onstop = () => {
    if (timer) clearTimeout(timer)
    // Order matters: blob and peak first, tracks after.
    const peak = meter.peak()
    const blob = new Blob(chunks, { type: mimeType })
    const result = { blob, bytes: blob.size, peak }
    releaseTracks()
    if (cancelled) {
      rejectDone(new Error('Recording cancelled'))
      return
    }
    resolveDone(result)
  }

  recorder.start()

  timer = setTimeout(() => {
    if (recorder.state === 'recording') {
      try { recorder.stop() } catch { /* */ }
      // Keep the audio: the owner finishes and transcribes it.
      opts.onMaxDuration?.()
    }
  }, opts.maxMs)

  return {
    cancel() {
      cancelled = true
      if (timer) clearTimeout(timer)
      if (recorder.state !== 'inactive') {
        try { recorder.stop() } catch { /* */ }
      } else {
        releaseTracks()
        rejectDone(new Error('Recording cancelled'))
      }
    },
    stop() {
      if (recorder.state !== 'inactive') {
        try {
          recorder.stop()
        } catch (e) {
          rejectDone(e)
        }
      }
      return done
    },
  }
}
