import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import test from 'node:test'
import { waitForHealth } from '../src/server.mjs'

test('waitForHealth rejects when child exits', async () => {
  const proc = spawn(process.execPath, ['-e', 'process.exit(3)'])
  await new Promise((r) => proc.once('exit', r))
  const stub = {
    get exitCode() {
      return proc.exitCode
    },
  }
  await assert.rejects(() => waitForHealth(stub, 1500), /exited/)
})