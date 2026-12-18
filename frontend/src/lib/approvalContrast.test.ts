import { strict as assert } from 'node:assert'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

// The approval rows and command docks paint a fixed dark background in both themes.
// `text-ink` is near-black in the light theme, so using it there makes labels vanish
// (the Reject / Always allow buttons were unreadable). Use fixed light colours instead.
const ALWAYS_DARK = [
  'ApprovalFrame.tsx',
  'LocalApprovalCard.tsx',
  'GitApprovalCard.tsx',
  'AwsApprovalCard.tsx',
  'AppCaptureDock.tsx',
  'BrowserAgentDock.tsx',
  'LocalTerminalDock.tsx',
  'GitTerminalDock.tsx',
]

for (const file of ALWAYS_DARK) {
  test(`${file} does not use theme-dependent text colours on its dark background`, () => {
    const src = readFileSync(new URL(`../components/${file}`, import.meta.url), 'utf8')
    assert.doesNotMatch(src, /\btext-ink\b/)
  })
}

test('ApprovalFrame paints its own dark base so its text is readable anywhere', () => {
  const src = readFileSync(new URL('../components/ApprovalFrame.tsx', import.meta.url), 'utf8')
  assert.match(src, /bg-\[#0c1014\]/)
})
