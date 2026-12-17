import test from 'node:test'
import assert from 'node:assert/strict'
import { FILE_PAGE_SIZE, fileListPage, folderListState, needsFileAttention } from './fileList.ts'
import type { SessionFile } from '../types/index.ts'

function row(filename: string, disk_state: SessionFile['disk_state'] = 'applied'): SessionFile {
  return { id: filename, session_id: 's', filename, repo_path: filename, disk_state,
    language: 'json', created_at: '', lines: 1, symbol_count: 0 }
}

test('search uses the full path, not just the basename or file contents', () => {
  const desktop = row('desktop/package.json')
  const frontend = { ...row('frontend/package.json'), content: 'desktop/package.json' }
  const input = [frontend, desktop]
  assert.deepEqual(fileListPage(input, ' DESKTOP\\pack ', 0).rows, [desktop])
  assert.deepEqual(fileListPage(input, 'package.json', 0).rows, input)
  assert.deepEqual(fileListPage(input, 'missing', 1), { rows: [], page: 0, total: 0, start: 0 })
})

test('2,000 files paginate without duplicates and clamp on deletion or search', () => {
  const files = Array.from({ length: 2000 }, (_, i) => row(`packages/${i}/index.ts`))
  const seen: SessionFile[] = []
  for (let page = 0; page < Math.ceil(files.length / FILE_PAGE_SIZE); page++) {
    const result = fileListPage(files, '', page)
    assert.ok(result.rows.length <= 50)
    seen.push(...result.rows)
  }
  assert.deepEqual(seen, files)
  const last = fileListPage(files, '1999/index', 39)
  assert.equal(last.page, 0)
  assert.deepEqual(last.rows, files.slice(-1))
  assert.equal(fileListPage(files.slice(0, FILE_PAGE_SIZE), '', 1).page, 0)
})

test('attention is for exceptions, not uploads, pending saves, automatic drift or timestamps', () => {
  const refreshed = { ...row('one'), created_at: '2026-01-01', updated_at: '2026-02-02', edited: 0 }
  const uploaded = { ...row('upload'), disk_state: null, repo_path: null }
  const exceptions = [row('a', 'conflict'), row('b', 'removed'), row('c', 'missing'), row('d', 'unavailable')]
  const files = [uploaded, refreshed, row('three', 'pending'), row('four', 'outdated'), ...exceptions]
  assert.deepEqual(files.filter(needsFileAttention), exceptions)
  assert.equal(folderListState(uploaded), null)
})

test('mismatched paths and unverifiable linked files cannot show an all-clear', () => {
  const crossed = { ...row('desktop/package.json'), repo_path: 'frontend/package.json' }
  assert.equal(folderListState(crossed), 'unavailable')
  assert.equal(needsFileAttention(crossed), true)
  assert.equal(needsFileAttention({ ...row('a'), disk_state: null }), true)
})
