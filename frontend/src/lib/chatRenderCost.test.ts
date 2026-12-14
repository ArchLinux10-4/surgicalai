import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

// Typing in the composer re-renders ChatPanel on every keystroke. Anything that parses every diff
// card (JSON.parse of megabytes) must therefore be memoized on `messages`, never run per message
// inside the render: that made chats with code-edit history unusable to type in (about 140 ms per
// keystroke on a 29-message chat). Source guard, since the test setup has no React renderer.

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const chatPanel = fs.readFileSync(path.join(SRC, 'components', 'ChatPanel.tsx'), 'utf8')

test('supersededKeysByMessage is computed once in a useMemo keyed on messages', () => {
  const calls = chatPanel.match(/supersededKeysByMessage\(/g) || []
  assert.equal(calls.length, 1, 'only one call site, inside the memo')
  assert.match(chatPanel, /useMemo\(\(\) => supersededKeysByMessage\(messages\), \[messages\]\)/)
})

test('the message list does not call it per message', () => {
  const start = chatPanel.indexOf('{messages.map((msg, i) => (')
  assert.ok(start > 0)
  const block = chatPanel.slice(start, start + 600)
  assert.ok(!block.includes('supersededKeysByMessage'), 'must read the memoized map instead')
})
