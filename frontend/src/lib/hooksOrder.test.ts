import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

// React error #310 ("Rendered more hooks than during the previous render")
// white-screens the whole app. It happens when a component returns early
// BEFORE calling a hook and the early-return condition later flips.
// SurgicalAI hit it for real: the Edit-mode card has no `confidence` while QA
// runs, the heal update adds it, ConfidenceBadge had `return null` above its
// useEffect, and the chat crashed the moment a heal landed.
//
// There is no DOM/React renderer in this test setup, so this is a source
// guard: in a top-level `function Component(...)`, no hook call may appear
// after a top-level single-line `if (...) return ...`.

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

function tsxFiles(dir: string, out: string[] = []): string[] {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name)
    if (e.isDirectory()) tsxFiles(p, out)
    else if (p.endsWith('.tsx')) out.push(p)
  }
  return out
}

const HOOK = /^ {2}(?:(?:const|let)\b.*)?\buse[A-Z]\w*\s*[(<]/
const EARLY_RETURN = /^ {2}if \(.*\) return\b.*$/

export function findHooksAfterEarlyReturn(source: string): string[] {
  const problems: string[] = []
  let fn: string | null = null
  let returnLine = 0
  source.split('\n').forEach((line, i) => {
    const m = line.match(/^(?:export )?(?:default )?function (\w+)\(/)
    if (m) {
      fn = m[1]
      returnLine = 0
    } else if (/^}/.test(line)) {
      fn = null
      returnLine = 0
    } else if (fn) {
      if (!returnLine && EARLY_RETURN.test(line)) returnLine = i + 1
      else if (returnLine && HOOK.test(line)) {
        problems.push(`${fn}: hook at line ${i + 1} follows early return at line ${returnLine}`)
      }
    }
  })
  return problems
}

test('the guard detects the exact pattern that crashed the heal card', () => {
  const bad = [
    'function Badge({ change }: { change: any }) {',
    '  const [open, setOpen] = useState(false)',
    "  if (typeof change?.confidence !== 'number') return null",
    '  useEffect(() => {}, [open])',
    '  return null',
    '}',
  ].join('\n')
  assert.equal(findHooksAfterEarlyReturn(bad).length, 1)
})

test('the guard accepts an early return placed below every hook', () => {
  const ok = [
    'function Badge({ change }: { change: any }) {',
    '  const [open, setOpen] = useState(false)',
    '  useEffect(() => {}, [open])',
    "  if (typeof change?.confidence !== 'number') return null",
    '  return null',
    '}',
  ].join('\n')
  assert.deepEqual(findHooksAfterEarlyReturn(ok), [])
})

test('no component calls a hook after an early return', () => {
  const found: string[] = []
  for (const file of tsxFiles(SRC)) {
    for (const p of findHooksAfterEarlyReturn(fs.readFileSync(file, 'utf8'))) {
      found.push(`${path.relative(SRC, file)} ${p}`)
    }
  }
  assert.deepEqual(found, [])
})
