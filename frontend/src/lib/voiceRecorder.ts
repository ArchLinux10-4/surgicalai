/** Injectable MediaRecorder session; builds the blob before releasing tracks. */

export type MeterHandle = {
  peak: () => number
  close: () => void
}

export type VoiceRecorderHandle = {
  stop: () => Promise<{ blob: Blob; bytes: number; peak: number }>
  cancel: () => void
  onListening?: () => void
}

export type StartVoiceRecorderOpts = {
  getUserMedia: (c: MediaStreamConstraints) => Promise<MediaStream>
  RecorderCtor: typeof MediaRecorder
  mime: string
  maxMs: number
  createMeter: (stream: MediaStream) => MeterHandle
  onListening?: () => void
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
  let mimeType = opts.mime || 'audio/webm'
  let cancelled = false
  let stopResolve: ((v: { blob: Blob; bytes: number; peak: number }) => void) | null = null
  let stopReject: ((e: unknown) => void) | null = null

  const recorder = new opts.RecorderCtor(
    stream,
    opts.mime ? { mimeType: opts.mime } : undefined,
  )
  mimeType = recorder.mimeType || mimeType

  const releaseTracks = () => {
    stream.getTracks().forEach((t) => t.stop())
    meter.close()
  }

  let timer: ReturnType<typeof setTimeout> | null = null

  recorder.ondataavailable = (e: BlobEvent) => {
    if (e.data.size > 0) chunks.push(e.data)
  }

  recorder.onstart = () => {
    opts.onListening?.()
  }

  recorder.onerror = () => {
    releaseTracks()
    if (timer) clearTimeout(timer)
    stopReject?.(new Error('Recording failed'))
    stopResolve = null
    stopReject = null
  }

  recorder.onstop = () => {
    if (timer) clearTimeout(timer)
    const peak = meter.peak()
    const blob = new Blob(chunks, { type: mimeType })
    const bytes = blob.size
    releaseTracks()
    if (cancelled) {
      stopResolve = null
      stopReject = null
      return
    }
    stopResolve?.({ blob, bytes, peak })
    stopResolve = null
    stopReject = null
  }

  recorder.start()

  timer = setTimeout(() => {
    if (recorder.state === 'recording') {
      try { recorder.stop() } catch { /* */ }
    }
  }, opts.maxMs)

  return {
    onListening: opts.onListening,
    cancel() {
      cancelled = true
      if (timer) clearTimeout(timer)
      if (recorder.state !== 'inactive') {
        try { recorder.stop() } catch { /* */ }
      } else {
        releaseTracks()
      }
    },
    stop() {
      return new Promise((resolve, reject) => {
        stopResolve = resolve
        stopReject = reject
        if (recorder.state === 'inactive') {
          const blob = new Blob(chunks, { type: mimeType })
          resolve({ blob, bytes: blob.size, peak: meter.peak() })
          return
        }
        try {
          recorder.stop()
        } catch (e) {
          reject(e)
        }
      })
    },
  }
}