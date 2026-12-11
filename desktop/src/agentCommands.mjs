// Commands for the use_browser tool. The existing `evaluate` command returns a bare value
// (cdp.mjs evaluateOn), and the Python bridge discards anything that is not an object, so
// the agent gets its own commands that always return an object.

function debuggerFor(tabs, index) {
  const tab = tabs.tabs?.[index ?? tabs.active]
  const dbg = tab?.view?.webContents?.debugger
  if (!dbg || !dbg.isAttached()) throw new Error('NOT_RUNNING')
  return dbg
}

export function createAgentCommands(tabs) {
  return new Map([
    ['agentEval', async (args) => {
      const dbg = debuggerFor(tabs, args.tab)
      const res = await dbg.sendCommand('Runtime.evaluate', {
        expression: String(args.expression || ''),
        returnByValue: true,
        awaitPromise: true,
        timeout: Number(args.timeout_ms) || 10000,
      })
      if (res.exceptionDetails) {
        const d = res.exceptionDetails
        return { error: String(d.exception?.description || d.text || 'evaluate failed').slice(0, 500) }
      }
      return { value: res.result?.value ?? null }
    }],
    ['agentInput', async (args) => {
      const dbg = debuggerFor(tabs, args.tab)
      if (args.kind === 'click') {
        const x = Number(args.x)
        const y = Number(args.y)
        const count = Number(args.count) === 2 ? 2 : 1
        await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y })
        for (let n = 1; n <= count; n++) {
          await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: n })
          await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: n })
        }
        return {}
      }
      if (args.kind === 'key') {
        const base = {
          key: String(args.key || ''),
          code: String(args.code || ''),
          windowsVirtualKeyCode: Number(args.vk) || 0,
          nativeVirtualKeyCode: Number(args.vk) || 0,
        }
        const down = args.text ? { ...base, text: String(args.text) } : base
        // Chromium drops key events for a page that is not focused (hidden tab, app in the
        // background, http pages). Focus emulation makes the page accept them. It is turned
        // off again straight after so the user's page behaves normally.
        await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
        try {
          await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyDown', ...down })
          await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', ...base })
        } finally {
          await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: false }).catch(() => {})
        }
        return {}
      }
      if (args.kind === 'text') {
        await dbg.sendCommand('Input.insertText', { text: String(args.text || '').slice(0, 4000) })
        return {}
      }
      throw new Error(`Unknown agent input: ${args.kind}`)
    }],
  ])
}
