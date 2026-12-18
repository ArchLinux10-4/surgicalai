import { createHash } from 'node:crypto'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ChatMessage, SessionFile } from '../types/index.ts'
import { githubPr, persistedRelease, receiptFor, recoveryAction, releaseRequest, releaseTargets, retainFailedWrite, reviewTracker, watchRelease } from './releaseReview.ts'

const sid = 'chat'
const files = ['one', 'two'].map(id => ({ id, filename: id, repo_path: id, session_id: sid,
  base_sha: createHash('sha256').update(id).digest('hex'), disk_state: 'applied',
})) as SessionFile[]
const proposal = {changes_by_file: Object.fromEntries(files.map(({id}) => [id, {file_id: id, changes: [{id: id + 'Edit'}]}]))}
const messages: ChatMessage[] = [
  {id: 'req', session_id: sid, role: 'user', content: 'Bump the version and open a PR.', created_at: ''},
  {id: 'answer', session_id: sid, role: 'assistant', content: '', created_at: '', message_type: 'natural_result', surgical_data: JSON.stringify(proposal)},
]
const save = (id: string, disk = true) => ({kind: 'save' as const, id, ids: [id + 'Edit'], disk, content: id})
const tracker = () => reviewTracker(releaseTargets(sid, messages, files)!)

test('only concrete release imperatives produce the UI hint', () => {
  for (const text of ['Read this:\ncreate a PR', 'Check the PR', 'Please draft the PR', '“Open a PR”', 'Review this:\n> create PR', 'Create PR guidelines']) assert.equal(releaseRequest(text), false)
  for (const text of ['create PR and merge to main, bump, give me Mac publish script', 'Create a pull request', 'Bump to 1.2.3, then open a PR and merge it', 'Please create and merge a PR', 'Push it and submit a GitHub pull request']) assert.ok(releaseRequest(text))
  for (const text of ['push it', 'git publish', 'Merge PR #42', 'Open PR #99', 'Create a PR description', 'Open a draft PR', 'Create the PR template']) assert.equal(releaseRequest(text), false)
  for (const text of ['What is the PR status?', 'Do not create a PR', 'Write the release notes', 'Explain how to push it', 'continue', 'Fix the GitHub button', 'Bump the version only', 'Give me the Mac publish script', 'Inspect this:\n<!--PASTED_BLOCK 10-->\ncreate a PR', 'Read this:\n```\ngit publish\n```']) assert.equal(releaseRequest(text), false)
})

test('resolve persisted IDs only for the same prompt and exact path/change sets', () => {
  const targets = releaseTargets(sid, messages, files)!
  const saved = messages.map(m => ({...m, id: 'server-' + m.id}))
  const match = (msgs: ChatMessage[]) => persistedRelease(sid, messages[0].content, targets, msgs, files)
  assert.deepEqual(match(saved), {request_id: 'server-req', answer_id: 'server-answer', paths: ['one', 'two']})
  assert.equal(match([{...saved[0], content: 'Open another PR'}, saved[1]]), undefined)
  const both = proposal.changes_by_file
  for (const changes_by_file of [{one: both.one}, {...both, extra: both.one}, {...both, one: {file_id: 'one', changes: [{id:'changed'}]}}]) {
    assert.equal(match([saved[0], {...saved[1], surgical_data: JSON.stringify({changes_by_file})}]), undefined)
  }
})

test('render only HTTPS github.com pull request URLs', () => {
  const url = 'https://github.com/owner/repo/pull/123'
  assert.equal(githubPr(url), url)
  for (const value of ['https://github.com.evil.test/a/b/pull/12', 'javascript:alert(1)', 'https://github.com@evil.test/a/b/pull/1', 'https://github.com/a/b/issues/1']) assert.equal(githubPr(value), '')
})

test('binds to immediately preceding request, exact session, file identities and complete result', () => {
  assert.equal(releaseTargets(sid, messages, files)?.size, 2)
  assert.equal(releaseTargets('other', messages, files), undefined)
  assert.equal(releaseTargets(sid, [...messages, messages[0]], files), undefined)
  assert.equal(releaseTargets(sid, messages, [files[0], {...files[1], id: 'other'}]), undefined)
  for (const patch of [{_aborted: true}, {surgical_data: 'bad'}, ...[{failed_steps: [{}]}, {new_files: [{}]}, {skipped_changes: [{}]}, {recovered: true}].map(extra => ({surgical_data: JSON.stringify({...proposal, ...extra})}))]) {
    assert.equal(releaseTargets(sid, [messages[0], {...messages[1], ...patch}], files), undefined)
  }
})

test('refresh, partial apply and session copy do not activate; exact manual disk receipt does', async () => {
  const t = tracker()
  assert.equal(t.matches(sid, files), false)
  assert.equal(await t.record(save('one')), false)
  assert.equal(await t.record(save('two', false)), false)
  assert.equal(t.matches(sid, files), false)
  assert.equal(await t.record({kind: 'folder', ids: ['two']}), true)
  assert.ok(t.matches(sid, files))
  assert.equal(t.matches('other', files), false)
  assert.equal(t.matches(sid, [files[0], {...files[1], base_sha: 'changed'}]), false)
  assert.equal(t.matches(sid, [files[0], {...files[1], disk_state: 'conflict'}]), false)
  assert.equal(await t.record({kind: 'invalidate'}), false)
  assert.equal(t.matches(sid, files), false)
})

test('automatic disk saves must cover each change once and no unrelated changes', async () => {
  const t = tracker()
  assert.equal(await t.record(save('one')), false)
  assert.equal(await t.record(save('two')), true)
  assert.equal(await t.record(save('one')), false)
  for (const receipt of [save('other'), {...save('one'), ids: ['twoEdit']}, {kind: 'folder' as const, ids: ['one']}]) {
    const other = tracker()
    await other.record(receipt)
    await other.record(save('one'))
    assert.equal(await other.record(save('two')), false)
  }
})

test('a request completing after unmount cannot wake another session or a newer turn', () => {
  let events = 0
  const stop = watchRelease(sid, () => events++)
  const late = receiptFor(sid)
  stop()
  const next = watchRelease(sid, () => events++)
  late(save('one'))
  receiptFor('other')(save('one'))
  assert.equal(events, 0)
  receiptFor(sid)(save('two'))
  assert.equal(events, 1)
  next()
})

test('no blind Retry even on a read error; exact status requires full commit and branch', () => {
  assert.equal(recoveryAction('topic', 'a'.repeat(40)), 'check')
  assert.equal(recoveryAction('', 'a'.repeat(40)), 'review')
  assert.equal(recoveryAction('topic', 'bec371f'), 'review')
  assert.equal(recoveryAction('topic', ''), 'review')
  const read = {sessionId: sid, ok: false, action: 'fetch'}
  for (const action of ['publish', 'push', 'pr_create', 'pr_merge', 'pr_ready']) {
    const write = {...read, action}
    assert.ok(retainFailedWrite(write, read))
    assert.equal(retainFailedWrite(write, {...read, sessionId: 'other'}), false)
    assert.equal(retainFailedWrite(write, write), false)
    assert.equal(retainFailedWrite(write, {...write, ok: true}), false)
  }
})
