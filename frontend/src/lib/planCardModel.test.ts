import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  isPlanReply,
  planAction,
  planBody,
  planDocumentBody,
  planOverview,
  planTabBadge,
  rowState,
  todoSummary,
} from './planCardModel.ts'
import type { PlanTask } from '../types/index.ts'

const task = (partial: Partial<PlanTask> & Pick<PlanTask, 'id'>): PlanTask => ({
  seq: 1,
  title: 'title',
  detail: '',
  filename: 'a.ts',
  symbol: 'X',
  status: 'pending',
  ...partial,
})

describe('planOverview', () => {
  it('skips headings and returns first prose paragraph', () => {
    const md = '# Dark mode\n\nAdds a theme store and persists the choice.\n\n- step 1'
    assert.equal(planOverview(md), 'Adds a theme store and persists the choice.')
  })

  it('strips implementation_plan fence', () => {
    const md = 'Intro line.\n```implementation_plan\n[]\n```'
    assert.equal(planOverview(md), 'Intro line.')
  })

  it('drops a dangling repo call from the plan body', () => {
    const md = 'Lead in.\n\n<repo_request>{"tool":"search_repo"}</parameter>\n</invoke>\n```implementation_plan\n{"steps":[]}\n```'
    assert.equal(planBody(md).includes('repo_request'), false)
    assert.equal(planBody(md), 'Lead in.')
  })

  it('skips mermaid fence and uses later prose', () => {
    const md = [
      '# Plan',
      '',
      '## Flow',
      '```mermaid',
      'flowchart TD',
      '  A-->B',
      '```',
      '',
      '## Overview',
      'Real overview sentence.',
    ].join('\n')
    assert.equal(planOverview(md), 'Real overview sentence.')
  })

  it('clamps long overview', () => {
    const long = 'x'.repeat(400)
    assert.equal(planOverview(`# T\n\n${long}`, 50).length, 50)
    assert.match(planOverview(`# T\n\n${long}`, 50), /…$/)
  })
})

describe('rowState', () => {
  it('maps task statuses', () => {
    assert.equal(rowState(task({ id: '1', status: 'done' }), 'ready'), 'done')
    assert.equal(rowState(task({ id: '1', status: 'running' }), 'implementing'), 'running')
    assert.equal(rowState(task({ id: '1', status: 'blocked' }), 'ready'), 'blocked')
    assert.equal(rowState(task({ id: '1', status: 'error' }), 'ready'), 'blocked')
  })

  it('treats pending with summary as blocked when not implementing', () => {
    assert.equal(
      rowState(task({ id: '1', status: 'pending', result_summary: 'missing' }), 'ready'),
      'blocked',
    )
    assert.equal(
      rowState(task({ id: '1', status: 'pending', result_summary: 'missing' }), 'implementing'),
      'pending',
    )
  })
})

describe('planAction', () => {
  const pending = [task({ id: '1', status: 'pending' })]

  it('offers stop while implementing', () => {
    assert.deepEqual(planAction('implementing', pending, true), {
      kind: 'stop',
      label: 'Stop',
      disabled: false,
    })
  })

  it('offers build when ready with pending', () => {
    assert.deepEqual(planAction('ready', pending, false), {
      kind: 'build',
      label: 'Build',
      disabled: false,
    })
  })

  it('offers retry when some done and some pending', () => {
    const tasks = [
      task({ id: '1', status: 'done' }),
      task({ id: '2', status: 'pending' }),
    ]
    assert.deepEqual(planAction('blocked', tasks, false), {
      kind: 'retry',
      label: 'Retry remaining',
      disabled: false,
    })
  })

  it('shows built when every task is done', () => {
    assert.deepEqual(planAction('complete', [task({ id: '1', status: 'done' })], false), {
      kind: 'built',
      label: 'Built',
      disabled: true,
    })
  })

  it('hides built when a complete phase still has an error or cancellation', () => {
    assert.equal(planAction('complete', [task({ id: '1', status: 'error' })], false).kind, 'none')
    assert.equal(planAction('complete', [task({ id: '1', status: 'cancelled' })], false).kind, 'none')
  })
})

describe('todoSummary', () => {
  it('returns phase-appropriate labels', () => {
    const tasks = [
      task({ id: '1', status: 'done', delivered: true }),
      task({ id: '2', status: 'pending' }),
    ]
    assert.equal(todoSummary('complete', tasks), '1 of 2 done')
    assert.deepEqual(planTabBadge('complete', tasks), { kind: 'attention', count: 1 })
    assert.equal(todoSummary('complete', tasks.slice(0, 1)), 'All done')
    assert.equal(todoSummary('implementing', tasks), 'Building 1 of 2')
    assert.equal(todoSummary('ready', [task({ id: '1', status: 'pending' })]), '1 to-do')
    assert.equal(
      todoSummary('ready', [task({ id: '1', status: 'pending', result_summary: 'fail' })]),
      '1 need work',
    )
  })
})

describe('planDocumentBody', () => {
  it('drops a leading heading that repeats the title', () => {
    const md = '# Add dark mode\n\nAdds a theme store.\n```implementation_plan\n[]\n```'
    assert.equal(planDocumentBody(md, 'Add dark mode'), 'Adds a theme store.')
  })

  it('keeps a heading that is not the title', () => {
    assert.equal(planDocumentBody('# Other\n\nBody', 'Add dark mode'), '# Other\n\nBody')
  })
})

describe('isPlanReply', () => {
  it('matches normalized plan document text', () => {
    const doc = '# Plan\n\nSame body.\n```implementation_plan\n[]\n```'
    const msg = '  # Plan \n\n Same body. '
    assert.equal(isPlanReply(msg, doc), true)
  })

  it('rejects different revision', () => {
    assert.equal(isPlanReply('Old plan text', 'New plan text'), false)
  })
})

describe('planTabBadge', () => {
  it('shows ready count', () => {
    assert.deepEqual(planTabBadge('ready', [task({ id: '1', status: 'pending' })]), {
      kind: 'ready',
      count: 1,
    })
  })
})