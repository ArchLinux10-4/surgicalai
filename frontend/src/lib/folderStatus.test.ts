import test from 'node:test'
import assert from 'node:assert/strict'
import { applyStagedToFiles, latestStagedEdits, stagedCountsFor } from './stagedFiles.ts'
import { buildChangeLedger } from './changeLedger.ts'
import { resolveChangeFile, verifyFileRead } from './fileIdentity.ts'

const paths = ['desktop/package.json', 'desktop/package-lock.json', 'frontend/package.json']
const messages = [{id:'m', message_type:'natural_result', created_at:'2026-12-17T20:00:00Z', surgical_data: JSON.stringify({
  changes_by_file: Object.fromEntries(paths.slice(0,2).map((filename,i)=>[filename,{filename,file_id:String(i),changes:[{id:`c${i}`,diff:'-107\n+108'}]}])),
})}]
const rows = paths.map((filename,i)=>({id:String(i),session_id:'s',filename,repo_path:filename,edited:i<2?1:0,language:'json',lines:1,symbol_count:0,created_at:'',disk_state:'applied' as const}))
test('desktop/package.json never borrows a badge or stats for frontend/package.json',()=>{
  const proposals = latestStagedEdits(messages)
  const result = applyStagedToFiles(rows,proposals,'s')
  assert.deepEqual(result[2], rows[2])
  assert.equal(stagedCountsFor(paths[2],proposals),null)
  assert.deepEqual(result.map(f=>f.disk_state),['applied','applied','applied'])
})
test('real conflicts are review, not ordinary unsaved edits',()=>{
  const ledger = buildChangeLedger({messages,sessionId:'s',sessionFiles:rows.map(f=>({...f,disk_state:'conflict'})),appliedIds:new Set(['c0','c1'])})
  assert.equal(ledger.unsavedFiles,0)
  assert.equal(ledger.status,'attention')
})
test('folder-only drift does not resurrect a completed save',()=>{
  const ledger = buildChangeLedger({messages,sessionId:'s',sessionFiles:rows.map(f=>({...f,disk_state:'outdated'})),appliedIds:new Set(['c0','c1'])})
  assert.equal(ledger.unsavedFiles,0)
  assert.equal(ledger.status,'outdated')
})
test('unrelated session-only files and ambiguous bare names never inherit disk status',()=>{
  const staged = latestStagedEdits([{surgical_data:JSON.stringify({changes_by_file:{'package.json':{changes:[]}}})}])
  const result = applyStagedToFiles(rows,staged,'s')
  assert.deepEqual(result.slice(0,3),rows)
  assert.equal(result[3]?.disk_state,null)
})

test('only a missing ID can recover by an exact, unique session path', () => {
  assert.equal(resolveChangeFile(rows, 's', paths[0], { file_id: '' }), rows[0])
  assert.equal(resolveChangeFile(rows, 's', 'package.json', {}), undefined)
  assert.equal(resolveChangeFile(rows, 's', paths[0], { file_id: rows[2].id }), undefined)
  assert.equal(resolveChangeFile(rows, 's', paths[0], { filename: paths[2] }), undefined)
  assert.equal(resolveChangeFile(rows, 'other', paths[0], {}), undefined)
  assert.equal(resolveChangeFile([...rows, { ...rows[0], id: 'twin' }], 's', paths[0], {}), undefined)
  assert.equal(resolveChangeFile([{ ...rows[0], id: 'staged:x' }], 's', paths[0], {}), undefined)
  assert.equal(resolveChangeFile([{ ...rows[0], repo_path: paths[2] }], 's', paths[0], { file_id: rows[0].id }), undefined)
})

test('a stale or crossed ID cannot queue a save or produce an all-clear', () => {
  for (const id of ['detached', rows[2].id]) {
    const broken = messages.map(message => {
      const data = JSON.parse(message.surgical_data)
      data.changes_by_file[paths[0]].file_id = id
      return {...message, surgical_data: JSON.stringify(data)}
    })
    const ledger = buildChangeLedger({messages: broken, sessionId:'s', sessionFiles:rows.map(row => ({...row,disk_state:'pending'})), appliedIds:new Set(['c0','c1'])})
    assert.equal(ledger.status, 'attention')
    assert.equal(ledger.files[0].fileId, '')
    assert.deepEqual(ledger.pendingIds, [rows[1].id])
  }
})

test('unrelated folder changes suppress green but are never silently added to bulk save', () => {
  for (const disk_state of ['pending','outdated','missing','removed','conflict','unavailable']) {
    const ledger = buildChangeLedger({messages,sessionId:'s',sessionFiles:[...rows.slice(0,2),{...rows[2],disk_state}],appliedIds:new Set(['c0','c1'])})
    assert.equal(ledger.status, 'none')
    assert.deepEqual(ledger.pendingIds, [])
  }
})

test('folder GET must match its session, ID and full path and include content_sha', () => {
  const source = {...rows[0], content_sha:'original', disk_revision:'pending-revision',disk_state:'pending'}
  const check = (file: typeof source) => verifyFileRead(file,'s',source.id,source.filename)
  assert.doesNotThrow(() => check(source))
  for (const change of [{id: rows[2].id},{filename:paths[2]},{repo_path:paths[2]},{content_sha:''},{session_id:'other'}]) {
    assert.throws(() => check({...source,...change}),/no longer matches/)
  }
})

test('messages of an old session cannot attach themselves to a new session by path', () => {
  const ledger = buildChangeLedger({messages:messages.map(m => ({...m,session_id:'old'})),sessionId:'s',sessionFiles:rows,appliedIds:new Set()})
  assert.equal(ledger.status,'none')
  assert.deepEqual(ledger.files, [])
})
