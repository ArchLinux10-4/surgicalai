import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyRecording,
  MIN_AUDIO_BYTES,
  SILENT_PEAK_THRESHOLD,
} from './voiceMode.ts'
import { startVoiceRecorder, type MeterHandle } from './voiceRecorder.ts'

type RecorderListener = (e?: unknown) => void

class FakeMediaRecorder {
  static isTypeSupported = () => true
  state: 'inactive' | 'recording' = 'inactive'
  mimeType = 'audio/webm'
  ondataavailable: RecorderListener | null = null
  onstart: RecorderListener | null = null
  onstop: RecorderListener | null = null
  onerror: RecorderListener | null = null
  private readonly chunks: Uint8Array[]

  constructor(
    _stream: unknown,
    _opts?: { mimeType?: string },
    chunks: Uint8Array[] = [new Uint8Array([1, 2, 3]), new Uint8Array([4, 5])],
  ) {
    this.chunks = chunks
  }

  start() {
    this.state = 'recording'
    this.onstart?.()
  }

  stop() {
    for (const c of this.chunks) {
      this.ondataavailable?.({ data: new Blob([Buffer.from(c)]) } as BlobEvent)
    }
    this.state = 'inactive'
    this.onstop?.()
  }
}

function fakeMeter(peak = 0.05): MeterHandle {
  return { peak: () => peak, close: () => {} }
}

test('startVoiceRecorder builds blob before stopping tracks', async () => {
  const tracks: { stopped: boolean }[] = [{ stopped: false }]
  const stream = {
    getTracks: () => [
      {
        stop() {
          tracks[0].stopped = true
        },
      },
    ],
  }
  const session = await startVoiceRecorder({
    getUserMedia: async () => stream as MediaStream,
    RecorderCtor: FakeMediaRecorder as unknown as typeof MediaRecorder,
    mime: 'audio/webm',
    maxMs: 60_000,
    createMeter: () => fakeMeter(),
  })
  const result = await session.stop()
  assert.ok(result.bytes > 0)
  assert.equal(result.bytes, result.blob.size)
  assert.ok(tracks[0].stopped)
})

test('cancel does not resolve stop with audio', async () => {
  let stopped = false
  const stream = {
    getTracks: () => [{ stop() { stopped = true } }],
  }
  const session = await startVoiceRecorder({
    getUserMedia: async () => stream as MediaStream,
    RecorderCtor: FakeMediaRecorder as unknown as typeof MediaRecorder,
    mime: 'audio/webm',
    maxMs: 60_000,
    createMeter: () => fakeMeter(),
  })
  session.cancel()
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(stopped, true)
})

test('classifyRecording empty, silent, ok', () => {
  assert.equal(classifyRecording({ bytes: 0, peak: 0 }), 'empty')
  assert.equal(
    classifyRecording({ bytes: MIN_AUDIO_BYTES, peak: SILENT_PEAK_THRESHOLD / 2 }),
    'silent',
  )
  assert.equal(classifyRecording({ bytes: MIN_AUDIO_BYTES, peak: 0.01 }), 'ok')
})