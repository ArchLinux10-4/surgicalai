import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readRewrite } from './promptRewrite.ts'

const encode = (event: object) => `data: ${JSON.stringify(event)}\n\n`
const draft = 'Check café totals.\n検証してください。'
const prefix = encode({ delta: 'Expert: Data QA\n' }) + encode({ delta: draft })

test('excerpt notice survives interruption and text progress fires exactly once', async () => {
  let starts = 0
  const result = await readRewrite(stream(encode({ excerpts: true }) + prefix, true), () => { starts++ })
  assert.equal(starts, 1)
  assert.deepEqual(result, { expert: 'Data QA', prompt: draft, excerpts: true, complete: false, reason: 'interrupted' })
})

function stream(text: string, broken = false) {
  const bytes = new TextEncoder().encode(text)
  let i = 0
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (i < bytes.length) controller.enqueue(bytes.slice(i, ++i))
      else if (broken) controller.error(new Error('connection lost'))
      else controller.close()
    },
  })
}

test('UTF-8, frames, and a specialty may be split across any network boundary', async () => {
  const result = await readRewrite(stream(prefix + encode({ end: 'complete' })))
  assert.deepEqual(result, { expert: 'Data QA', prompt: draft, complete: true, reason: 'complete' })
})

for (const [name, source] of Object.entries({
  timeout: stream(prefix + encode({ end: 'timeout' })),
  EOF: stream(prefix),
  disconnect: stream(prefix, true),
  truncated: stream(prefix + 'data: {"del'),
  interrupted: stream(prefix + encode({ end: 'interrupted' })),
})) {
  test(`${name} keeps the text, but never replaces the original`, async () => {
    const result = await readRewrite(source)
    assert.equal(result.complete, false)
    assert.equal(result.prompt, draft)
  })
}

test('an expert label is not draft text; a missing label leaves the text available for review', async () => {
  assert.equal((await readRewrite(stream(encode({ delta: 'Expert: Python QA\n' })))).prompt, '')
  const result = await readRewrite(stream(encode({ delta: draft }) + encode({ end: 'complete' })))
  assert.equal(result.complete, false)
  assert.equal(result.prompt, draft)
})
