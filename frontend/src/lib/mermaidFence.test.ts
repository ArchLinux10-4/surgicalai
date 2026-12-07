import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { splitOpenMermaid } from './mermaidFence.ts'
import { prepareAssistantMarkdown } from './prepareAssistantMarkdown.ts'

describe('splitOpenMermaid', () => {
  it('detects an open mermaid fence at the end', () => {
    const text = 'Here:\n```mermaid\nflowchart TD\n  A-->'
    assert.equal(splitOpenMermaid(text).open, true)
    assert.equal(splitOpenMermaid(text).before, 'Here:\n')
  })

  it('treats a closed mermaid fence as complete', () => {
    const text = 'Here:\n```mermaid\nflowchart TD\n  A-->B\n```'
    assert.equal(splitOpenMermaid(text).open, false)
    assert.equal(splitOpenMermaid(text).before, text)
  })

  it('flags only the last fence when the first is closed', () => {
    const text = '```mermaid\nA\n```\n\n```mermaid\nflow B'
    assert.equal(splitOpenMermaid(text).open, true)
    assert.equal(splitOpenMermaid(text).before, '```mermaid\nA\n```\n\n')
  })
})

describe('prepareAssistantMarkdown streaming mermaid', () => {
  it('replaces an incomplete mermaid fence with pending placeholder', () => {
    const text = 'Here:\n```mermaid\nflowchart TD\n  A-->'
    const out = prepareAssistantMarkdown(text, { streaming: true })
    assert.match(out, /```mermaid-pending/)
    assert.doesNotMatch(out, /A-->/)
  })
})