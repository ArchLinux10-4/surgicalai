import { strict as assert } from 'node:assert'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

// Some panels paint a fixed dark background in both themes. The theme text colours flip:
// `text-ink` is near-black in the light theme (unreadable, ~1.2:1) and `text-muted` is
// mid-grey (~2.3:1, below the 4.5:1 minimum). On those panels use fixed light colours
// (#e6edf3 for text, #9aa4ae for secondary text).
const read = (file: string) => readFileSync(new URL(`../components/${file}`, import.meta.url), 'utf8')

// Files whose content is entirely on a fixed dark background.
const ALWAYS_DARK = [
  'ApprovalFrame.tsx',
  'LocalApprovalCard.tsx',
  'GitApprovalCard.tsx',
  'AwsApprovalCard.tsx',
  'AppCaptureDock.tsx',
  'BrowserAgentDock.tsx',
  'LocalTerminalDock.tsx',
  'GitTerminalDock.tsx',
  'AwsTerminalDock.tsx',
]

for (const file of ALWAYS_DARK) {
  test(`${file} uses no theme-dependent text colours on its dark background`, () => {
    const src = read(file)
    assert.doesNotMatch(src, /\btext-ink\b/)
    assert.doesNotMatch(src, /\btext-muted\b/)
  })
}

test('ApprovalFrame paints its own dark base so its text is readable anywhere', () => {
  assert.match(read('ApprovalFrame.tsx'), /bg-\[#0c1014\]/)
})

// Files that mix a dark panel with ordinary themed UI: only the dark-panel patterns are banned.
test('Processes popup uses fixed colours on its dark panel', () => {
  const src = read('ProcessesChip.tsx')
  assert.doesNotMatch(src, /hover:text-ink/)
  assert.match(src, /bg-\[#0c1014\][^"]*text-\[#e6edf3\]/)
})

test('Mobile diff cards do not use faded theme ink on the dark diff panel', () => {
  const src = read('mobile/MobileDiffCard.tsx')
  // Both panels are `bg-[#0d0d0d]`; the rest of the card is themed and may use text-ink.
  assert.doesNotMatch(src, /'text-ink\/50'/) // unchanged diff lines
  assert.doesNotMatch(src, /leading-5 text-ink\/\d+/) // expanded file preview
  assert.doesNotMatch(src, /text-muted\/40 mt-1/) // "... more lines"
})

test('GitHub App panel text is fixed light grey, so its background must be solid dark', () => {
  const src = read('GitHubAppPanel.tsx')
  assert.match(src, /border-gray-700 bg-gray-900 p-4/)
})
