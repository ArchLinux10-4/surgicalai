import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import { PORT } from '../src/serverCore.mjs'

const root = path.dirname(fileURLToPath(new URL('../electron-builder.yml', import.meta.url)))

test('packaging identity constants', () => {
  const yml = fs.readFileSync(path.join(root, 'electron-builder.yml'), 'utf8')
  assert.match(yml, /appId:\s*com\.surgicalai\.desktop/)
  assert.match(yml, /productName:\s*SurgicalAI/)
  assert.equal(PORT, 47321)
})