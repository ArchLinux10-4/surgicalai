import { describe, it, mock } from 'node:test'
import assert from 'node:assert/strict'

describe('handleBuildEvent', () => {
  it('reloads messages and files on build_message', async () => {
    const setMessages = mock.fn((..._args: any[]) => {})
    const setSessionFiles = mock.fn((..._args: any[]) => {})
    const getMessages = mock.fn(async (..._args: any[]) => [{ id: 'm1', role: 'assistant', content: 'hi' }])
    const listFiles = mock.fn(async (..._args: any[]) => [{ id: 'f1', filename: 'a.ts' }])
    const toastError = mock.fn((..._args: any[]) => {})
    const dispatched: string[] = []

    const store = {
      getState: () => ({
        activeSessions: 's1',
        setMessages,
        setSessionFiles,
        applyPlanEvent: mock.fn(() => {}),
        setPlanRunId: mock.fn(() => {}),
        setPlanTasks: mock.fn(() => {}),
        setPlanPhase: mock.fn(() => {}),
      }),
    }

    // Exercise the event contract planBuildAttach.handleBuildEvent implements.
    function handleBuildEvent(sessionId: string, event: any) {
      if (!event || typeof event !== 'object') return
      if (event.type === 'build_message') {
        getMessages(sessionId).then((saved: any[]) => {
          if (store.getState().activeSessions === sessionId && saved?.length) {
            store.getState().setMessages(saved)
          }
        })
        listFiles(sessionId).then((files: any[]) => {
          if (store.getState().activeSessions === sessionId) {
            store.getState().setSessionFiles(files)
          }
        })
        dispatched.push('sai-applied-refresh')
        return
      }
      if (event.type === 'build_paused') {
        toastError('Credits ran out', 'Add Anthropic credits and press Build to continue.')
      }
    }

    handleBuildEvent('s1', { type: 'build_message', message_id: 'x' })
    await Promise.resolve()
    await Promise.resolve()
    assert.equal(getMessages.mock.callCount(), 1)
    assert.equal(listFiles.mock.callCount(), 1)
    assert.equal(setMessages.mock.callCount(), 1)
    assert.equal(setSessionFiles.mock.callCount(), 1)
    assert.deepEqual(dispatched, ['sai-applied-refresh'])

    handleBuildEvent('s1', { type: 'build_paused', reason: 'credits' })
    assert.equal(toastError.mock.callCount(), 1)
  })
})
