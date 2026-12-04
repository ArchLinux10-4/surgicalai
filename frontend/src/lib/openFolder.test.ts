import test from 'node:test'
import assert from 'node:assert/strict'
import { isLocalInstall, pickFolderChat, recentFolders } from './openFolderUtils.ts'
import type { ChatSession, Repository } from '../types'

const sess = (partial: Partial<ChatSession> & Pick<ChatSession, 'id'>): ChatSession => ({
  title: 'New Chat',
  file_path: null,
  model: 'gpt',
  created_at: '',
  updated_at: '',
  message_count: 0,
  ...partial,
})

const repo = (partial: Partial<Repository> & Pick<Repository, 'id'>): Repository => ({
  name: 'app',
  root_path: '/tmp/app',
  git_remote_url: '',
  github_owner: '',
  github_repo: '',
  github_linked: false,
  default_branch: 'main',
  auto_apply: false,
  removed: false,
  missing: false,
  is_git: true,
  dirty: false,
  suggested_github: null,
  ...partial,
})

test('isLocalInstall', () => {
  assert.equal(isLocalInstall(null), false)
  assert.equal(isLocalInstall(undefined), false)
  assert.equal(isLocalInstall({ is_hosted: true }), false)
  assert.equal(isLocalInstall({ is_hosted: false }), true)
})

test('pickFolderChat reuses empty chat in folder', () => {
  const sessions = [
    sess({ id: 'a', repository_id: 'r1', message_count: 0, file_count: 0 }),
    sess({ id: 'b', repository_id: 'r1', message_count: 2 }),
  ]
  assert.equal(pickFolderChat(sessions, 'r1')?.id, 'a')
})

test('pickFolderChat skips chats with files or messages', () => {
  const sessions = [
    sess({ id: 'a', repository_id: 'r1', file_count: 1 }),
    sess({ id: 'b', repository_id: 'r2' }),
  ]
  assert.equal(pickFolderChat(sessions, 'r1'), null)
})

test('recentFolders filters and limits', () => {
  const repos = [
    repo({ id: '1', removed: true }),
    repo({ id: '2', missing: true }),
    repo({ id: '3' }),
    repo({ id: '4' }),
    repo({ id: '5' }),
  ]
  assert.deepEqual(recentFolders(repos, 2).map((r) => r.id), ['3', '4'])
})