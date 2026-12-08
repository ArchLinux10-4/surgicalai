import assert from 'node:assert/strict'
import test, { mock } from 'node:test'
import { saveBlob } from './saveBlob.ts'

test('saveBlob clicks anchor with download set and revokes after delay', () => {
  let revoked: string | null = null
  const createdUrl = 'blob:fake'
  const origCreate = URL.createObjectURL
  const origRevoke = URL.revokeObjectURL
  URL.createObjectURL = () => createdUrl
  URL.revokeObjectURL = (u: string) => {
    revoked = u
  }

  let clickCount = 0
  let removed = false
  const anchor: Record<string, unknown> = {
    href: '',
    download: '',
    rel: '',
    style: { display: '' },
    click: () => {
      clickCount += 1
    },
    remove: () => {
      removed = true
    },
  }
  const appended: Element[] = []
  const doc = {
    createElement: (tag: string) => {
      assert.equal(tag, 'a')
      return anchor
    },
    body: { appendChild: (el: Element) => appended.push(el) },
  }
  const prevDoc = globalThis.document
  // @ts-expect-error test stub
  globalThis.document = doc

  mock.timers.enable({ apis: ['setTimeout'] })
  try {
    const blob = new Blob(['hello'], { type: 'text/plain' })
    saveBlob(blob, 'hello.txt')
    assert.equal(clickCount, 1)
    assert.equal(anchor.download, 'hello.txt')
    assert.equal(anchor.href, createdUrl)
    assert.equal(revoked, null)
    assert.equal(removed, true)
    assert.equal(appended.length, 1)
    mock.timers.tick(60_000)
    assert.equal(revoked, createdUrl)
  } finally {
    mock.timers.reset()
    globalThis.document = prevDoc
    URL.createObjectURL = origCreate
    URL.revokeObjectURL = origRevoke
  }
})