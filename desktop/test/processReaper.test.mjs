import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { reapAgentProcesses } from '../src/processReaper.mjs'

describe('processReaper', () => {
  it('clears registry when no matching processes', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-reap-'))
    const file = path.join(dir, 'agent-processes.json')
    fs.writeFileSync(file, JSON.stringify([{ pid: 999999, pgid: 999999, lstart: 'x', command: 'noop' }]))
    const killed = reapAgentProcesses(dir)
    assert.equal(killed, 0)
    assert.equal(fs.readFileSync(file, 'utf8'), '[]')
  })
})