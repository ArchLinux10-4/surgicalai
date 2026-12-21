import assert from 'node:assert/strict'
import test from 'node:test'
import { debugLogFilename, debugLogQuery, downloadDebugLog } from './debugLogExport.ts'

test('query never carries the token and only includes set filters', () => {
  assert.equal(debugLogQuery({}), '')
  assert.equal(debugLogQuery({ sessionId: ' abc ' }), 'session_id=abc')
  assert.equal(debugLogQuery({ sessionId: 's', userId: 'u', includeDebug: true }), 'session_id=s&user_id=u&include_debug=1')
  assert.ok(!debugLogQuery({ sessionId: 's' }).includes('token'))
})

test('filename follows the backend rule', () => {
  assert.equal(debugLogFilename({}), 'surgical_debug.jsonl')
  assert.equal(debugLogFilename({ sessionId: 'f6f979e0-0b50-4a19' }), 'surgical_debug_f6f979e0.jsonl')
  assert.equal(debugLogFilename({ sessionId: 'f6f979e0-0b50', userId: '7' }), 'surgical_debug_f6f979e0_u7.jsonl')
})

test('download sends the Authorization header and saves the blob', async () => {
  let seenUrl = ''
  let seenHeaders: Record<string, string> = {}
  let saved: { name: string; size: number } | null = null
  const out = await downloadDebugLog({
    baseUrl: 'https://api.example/api',
    token: 'tok',
    fetch: async (url, init) => {
      seenUrl = url
      seenHeaders = init.headers
      return { ok: true, status: 200, blob: async () => new Blob(['{"a":1}\n']) }
    },
    save: (blob, name) => { saved = { name, size: blob.size } },
  }, { sessionId: 'f6f979e0-aaaa' })
  assert.equal(seenUrl, 'https://api.example/api/debug/pipeline-log/download?session_id=f6f979e0-aaaa')
  assert.equal(seenHeaders.Authorization, 'Bearer tok')
  assert.ok(!seenUrl.includes('token'))
  assert.deepEqual(saved, { name: 'surgical_debug_f6f979e0.jsonl', size: 8 })
  assert.equal(out.filename, 'surgical_debug_f6f979e0.jsonl')
})

test('an error response never reaches save', async () => {
  let called = false
  await assert.rejects(
    downloadDebugLog({
      baseUrl: '/api', token: 't',
      fetch: async () => ({ ok: false, status: 403, blob: async () => new Blob(['x']) }),
      save: () => { called = true },
    }, {}),
    /HTTP 403/,
  )
  assert.equal(called, false)
})
