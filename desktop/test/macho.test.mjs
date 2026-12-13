import test from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const { isMachO } = require('../scripts/macho.cjs')

function tmpFile(bytes) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-macho-'))
  const file = path.join(dir, 'f')
  fs.writeFileSync(file, Buffer.from(bytes))
  return file
}

test('recognises thin and universal Mach-O headers', () => {
  assert.equal(isMachO(tmpFile([0xcf, 0xfa, 0xed, 0xfe, 0x0c, 0, 0, 1])), true) // 64-bit little endian (arm64)
  assert.equal(isMachO(tmpFile([0xfe, 0xed, 0xfa, 0xcf, 0, 0, 0, 0x0c])), true) // 64-bit big endian
  assert.equal(isMachO(tmpFile([0xce, 0xfa, 0xed, 0xfe, 7, 0, 0, 0])), true) // 32-bit
  assert.equal(isMachO(tmpFile([0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 2])), true) // universal, 2 archs
})

test('rejects Java classes, text, empty and missing files', () => {
  assert.equal(isMachO(tmpFile([0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 0x34])), false) // class file, version 52
  assert.equal(isMachO(tmpFile(Buffer.from('#!/bin/sh\necho hi\n'))), false)
  assert.equal(isMachO(tmpFile([])), false)
  assert.equal(isMachO(tmpFile([0xcf, 0xfa])), false)
  assert.equal(isMachO(path.join(os.tmpdir(), 'sai-macho-does-not-exist')), false)
})

test('agrees with `file` on real files', { skip: process.platform !== 'darwin' }, () => {
  const dirs = ['/usr/bin', '/usr/lib', path.dirname(process.execPath)]
  let checked = 0
  let machO = 0
  for (const dir of dirs) {
    let names
    try { names = fs.readdirSync(dir) } catch { continue }
    for (const name of names.slice(0, 120)) {
      const full = path.join(dir, name)
      let st
      try { st = fs.lstatSync(full) } catch { continue }
      if (!st.isFile()) continue
      const expected = /Mach-O/.test(execFileSync('file', ['-b', full], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }))
      assert.equal(isMachO(full), expected, full)
      checked += 1
      if (expected) machO += 1
    }
  }
  assert.ok(checked > 20 && machO > 5, `sample too small: ${checked} files, ${machO} Mach-O`)
})
