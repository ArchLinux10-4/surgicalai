import test from 'node:test'
import assert from 'node:assert/strict'
import {
  appendBuildCard,
  appendEdit,
  appendTool,
  noteText,
  noteThinking,
  textRange,
  type TimelineSegment,
} from './streamTimeline.ts'

test('tools, edits, and build cards append in order and ignore duplicates', () => {
  let rows: TimelineSegment[] = []
  rows = appendTool(rows, 't1', 1)
  rows = noteThinking(rows, 'start', '', 2)
  rows = noteThinking(rows, 'delta', 'Look at the file.', 3)
  rows = noteThinking(rows, 'end', '', 4)
  rows = appendTool(rows, 't1', 5)
  rows = appendEdit(rows, 'e1', 6)
  rows = appendBuildCard(rows, '1:le_1', 7)
  rows = appendBuildCard(rows, '2:le_1', 8)
  rows = noteText(rows, 0, 9)
  rows = noteText(rows, 4, 10)
  assert.deepEqual(rows.map((row) => row.kind), ['tool', 'thinking', 'edit', 'build_card', 'build_card', 'text'])
  assert.equal(rows[1].kind === 'thinking' && rows[1].text, 'Look at the file.')
  assert.equal(rows[3].kind === 'build_card' && rows[3].id, '1:le_1')
  assert.equal(rows[4].kind === 'build_card' && rows[4].id, '2:le_1')
})

test('a later thinking round is its own segment', () => {
  let rows: TimelineSegment[] = []
  rows = noteThinking(rows, 'start', '', 1)
  rows = noteThinking(rows, 'delta', 'First.', 2)
  rows = noteThinking(rows, 'end', '', 3)
  rows = noteText(rows, 0, 4)
  rows = noteThinking(rows, 'start', '', 5)
  rows = noteThinking(rows, 'delta', 'Second.', 6)
  const thoughts = rows.filter((row) => row.kind === 'thinking')
  assert.equal(thoughts.length, 2)
  assert.equal(thoughts[0].kind === 'thinking' && thoughts[0].text, 'First.')
  assert.equal(thoughts[1].kind === 'thinking' && thoughts[1].endedAt, null)
})

test('text offsets split the streaming message around later segments', () => {
  let rows: TimelineSegment[] = []
  rows = noteText(rows, 0, 1)
  rows = appendTool(rows, 'cmd', 2)
  rows = noteText(rows, 5, 3)
  const message = 'Hello world'
  assert.deepEqual(textRange(rows, 0, message.length), { from: 0, to: 5 })
  assert.deepEqual(textRange(rows, 2, message.length), { from: 5, to: message.length })
  assert.equal(message.slice(0, 5), 'Hello')
  assert.equal(message.slice(5), ' world')
})
