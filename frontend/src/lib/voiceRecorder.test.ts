import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyRecording,
  MIN_AUDIO_BYTES,
  SILENT_PEAK_THRESHOLD,
} from './voiceMode.ts'
import { startVoiceRecorder, type MeterHandle } from './voiceRecorder.ts'

type RecorderListener = (e?: unknown) => void

/** Fake recorder. Chunks are delivered on stop(), like the real API. */
class FakeMediaRecorder {
  static isTypeSupported = () => true
  static last: FakeMediaRecorder | null = null
  state: 'inactive' | 'recording' = 'inactive'
  mimeType = 'audio/webm'
  ondataavailable: RecorderListener | null = null
  onstart: RecorderListener | null = null
  onstop: RecorderListener | null = null
  onerror: RecorderListener | null = null
  private readonly chunks = [new Uint8Array([1, 2, 3]), new Uint8Array([4, 5])]

  constructor(_stream: unknown, _opts?: { mimeType?: string }) {
    FakeMediaRecorder.last = this
  }

  start() {
    this.state = 'recording'
    this.onstart?.()
  }

  stop() {
    if (this.state === 'inactive') return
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

function fakeStream(log: string[] = []) {
  return {
    getTracks: () => [{ stop() { log.push('tracks-stopped') } }],
  } as unknown as MediaStream
}

const Ctor = FakeMediaRecorder as unknown as typeof MediaRecorder

test('blob is built from both chunks before tracks are released', async () => {
  const log: string[] = []
  const OrigBlob = globalThis.Blob
  // Log when the blob is constructed so ordering is observable.
  globalThis.Blob = class extends OrigBlob {
    constructor(parts?: BlobPart[], opts?: BlobPropertyBag) {
      super(parts, opts)
      if ((parts?.length ?? 0) === 2) log.push('blob-built')
    }
  } as typeof Blob
  try {
    const session = await startVoiceRecorder({
      getUserMedia: async () => fakeStream(log),
      RecorderCtor: Ctor,
      mime: 'audio/webm',
      maxMs: 60_000,
      createMeter: () => fakeMeter(),
    })
    const result = await session.stop()
    assert.equal(result.bytes, 5)
    assert.equal(result.blob.size, 5)
    assert.deepEqual(log, ['blob-built', 'tracks-stopped'])
  } finally {
    globalThis.Blob = OrigBlob
  }
})

test('cancel releases tracks and delivers no audio', async () => {
  const log: string[] = []
  const session = await startVoiceRecorder({
    getUserMedia: async () => fakeStream(log),
    RecorderCtor: Ctor,
    mime: 'audio/webm',
    maxMs: 60_000,
    createMeter: () => fakeMeter(),
  })
  session.cancel()
  assert.deepEqual(log, ['tracks-stopped'])
  await assert.rejects(session.stop())
})

test('max duration keeps the audio and stop() still returns it', async () => {
  let maxFired = 0
  const session = await startVoiceRecorder({
    getUserMedia: async () => fakeStream(),
    RecorderCtor: Ctor,
    mime: 'audio/webm',
    maxMs: 5,
    createMeter: () => fakeMeter(),
    onMaxDuration: () => { maxFired++ },
  })
  await new Promise((r) => setTimeout(r, 30))
  assert.equal(maxFired, 1)
  assert.equal(FakeMediaRecorder.last?.state, 'inactive')
  const result = await session.stop()
  assert.equal(result.bytes, 5)
})

test('stop() twice returns the same recording', async () => {
  const session = await startVoiceRecorder({
    getUserMedia: async () => fakeStream(),
    RecorderCtor: Ctor,
    mime: 'audio/webm',
    maxMs: 60_000,
    createMeter: () => fakeMeter(),
  })
  const a = await session.stop()
  const b = await session.stop()
  assert.equal(a.bytes, b.bytes)
})

test('classifyRecording empty, silent, ok', () => {
  assert.equal(classifyRecording({ bytes: 0, peak: 0 }), 'empty')
  assert.equal(
    classifyRecording({ bytes: MIN_AUDIO_BYTES, peak: SILENT_PEAK_THRESHOLD / 2 }),
    'silent',
  )
  assert.equal(classifyRecording({ bytes: MIN_AUDIO_BYTES, peak: 0.01 }), 'ok')
})
