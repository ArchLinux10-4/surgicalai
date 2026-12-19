/**
 * Run from frontend/: node --experimental-strip-types --test src/api/streamDispatch.test.ts
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { dispatchStreamChunk } from './streamDispatch.ts'
import type { StreamHandlers } from './streamDispatch.ts'

function handlers(calls: string[]): StreamHandlers {
  const note = (name: string) => () => { calls.push(name) }
  return {
    onProgress: (msg) => calls.push(`progress:${msg}`),
    pushToken: (token) => calls.push(`token:${token}`),
    onResult: (result) => calls.push(`result:${result.ok}`),
    noteModel: (model) => calls.push(`model:${model}`),
    fireDone: () => calls.push('done'),
    onError: (err) => calls.push(`error:${err}`),
    onThinking: (_t, phase) => calls.push(`thinking:${phase}`),
    onPhase: (phase) => calls.push(`phase:${phase}`),
    onQaNote: (note) => calls.push(`qa:${note.level}`),
    onTask: (event) => calls.push(`task:${event.type}`),
    setSteerLive: (live) => calls.push(`steer:${live}`),
    getSendToServer: () => null,
    onEditLive: note('edit_live'),
    onPreviewCheck: note('preview'),
  }
}

describe('dispatchStreamChunk', () => {
  it('passes structured repair heartbeats through without requiring smart_result', () => {
    const frame = { type: 'qa_progress' as const, change_id: 'c', phase: 'fixing', window: 2, windows: 13, heartbeat: true }
    const seen: unknown[] = []
    dispatchStreamChunk(frame, { ...handlers([]), onQaProgress: event => seen.push(event) })
    assert.deepEqual(seen, [frame])
  })

  it('keeps the order of a recorded turn', () => {
    const calls: string[] = []
    const h = handlers(calls)
    const lines = [
      { type: 'thinking_start' },
      { type: 'thinking', content: 'Looking.' },
      { type: 'thinking_end' },
      { type: 'token', content: "I'll read the file." },
      { type: 'phase', phase: 'analyze' },
      { type: 'tool_activity', id: '1' },
      { type: 'smart_result', content: JSON.stringify({ ok: true }) },
      { type: 'qa_note', level: 'info', change_id: 'c1' },
      { type: 'done', model: 'grok-4' },
    ]
    for (const chunk of lines) dispatchStreamChunk(chunk as any, h)
    assert.deepEqual(calls, [
      'thinking:start',
      'thinking:delta',
      'thinking:end',
      "token:I'll read the file.",
      'phase:analyze',
      'result:true',
      'qa:info',
      'model:grok-4',
      'done',
    ])
  })

  it('does not call a handler for an unknown type', () => {
    const calls: string[] = []
    dispatchStreamChunk({ type: 'aws_done' } as any, handlers(calls))
    assert.deepEqual(calls, [])
  })

  it('leaves build events to the stream tap', () => {
    const calls: string[] = []
    dispatchStreamChunk({ type: 'build_edit', id: 'b0' } as any, handlers(calls))
    dispatchStreamChunk({ type: 'build_step', id: 0 } as any, handlers(calls))
    dispatchStreamChunk({ type: 'build_steps', steps: [] } as any, handlers(calls))
    assert.deepEqual(calls, [])
  })

  it('publishes browser approval and replies with browser_cli_response', async () => {
    const { subscribeBrowserAgentEvents } = await import('../lib/browserAgentEvents.ts')
    const seen: any[] = []
    const sent: any[] = []
    const off = subscribeBrowserAgentEvents((ev) => { seen.push(ev) })
    const h = { ...handlers([]), getSendToServer: () => (msg: unknown) => { sent.push(msg) } }
    dispatchStreamChunk({
      type: 'browser_approval_needed', session_id: 's1', host: 'shop.example.com',
      action: 'click', summary: 'click Buy', password: false,
    } as any, h)
    dispatchStreamChunk({ type: 'browser_action', session_id: 's1', action: 'click', target: 'e1', ok: true, url: 'u' } as any, h)
    off()
    assert.equal(seen[0].kind, 'approval')
    assert.equal(seen[0].host, 'shop.example.com')
    seen[0].reply({ action: 'approve', always: true })
    assert.deepEqual(sent, [{ type: 'browser_cli_response', action: 'approve', always: true }])
    assert.equal(seen[1].kind, 'action')
    assert.equal(seen[1].ok, true)
  })

  it('publishes app capture approval and replies with image', async () => {
    const { subscribeAppCaptureEvents } = await import('../lib/appCaptureEvents.ts')
    const seen: any[] = []
    const sent: any[] = []
    const off = subscribeAppCaptureEvents((ev) => { seen.push(ev) })
    const h = { ...handlers([]), getSendToServer: () => (msg: unknown) => { sent.push(msg) } }
    dispatchStreamChunk({
      type: 'app_capture_approval_needed', session_id: 's1', summary: 'screenshot SurgicalAI',
    } as any, h)
    off()
    assert.equal(seen[0].kind, 'approval')
    assert.equal(seen[0].summary, 'screenshot SurgicalAI')
    seen[0].reply({ action: 'approve', image_jpeg_b64: 'abc' })
    assert.deepEqual(sent, [{
      type: 'app_capture_cli_response', action: 'approve', image_jpeg_b64: 'abc',
    }])
  })
})
