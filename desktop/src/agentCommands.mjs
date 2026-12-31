// Commands for the use_browser tool. The existing `evaluate` command returns a bare value
// (cdp.mjs evaluateOn), and the Python bridge discards anything that is not an object, so
// the agent gets its own commands that always return an object.

function debuggerFor(tabs, index) {
  const tab = tabs.tabs?.[index ?? tabs.active]
  const dbg = tab?.view?.webContents?.debugger
  if (!dbg || !dbg.isAttached()) throw new Error('NOT_RUNNING')
  return dbg
}

/** A tab that never loaded anything has no document, so Runtime.evaluate on it never answers. */
function neverLoaded(tabs, index) {
  const wc = tabs.tabs?.[index ?? tabs.active]?.view?.webContents
  if (!wc || typeof wc.getURL !== 'function') return false
  return wc.getURL() === '' && !(typeof wc.isLoading === 'function' && wc.isLoading())
}

export const BLANK_PAGE_ERROR = 'BLANK_PAGE: this tab has no page loaded yet. Use navigate with a URL first.'

export function createAgentCommands(tabs) {
  return new Map([
    ['agentEval', async (args) => {
      const dbg = debuggerFor(tabs, args.tab)
      // Answer at once instead of letting the bridge time out after 7 to 12 seconds.
      if (neverLoaded(tabs, args.tab)) return { error: BLANK_PAGE_ERROR }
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
        // Callers give page coordinates; CDP input is in view coordinates, which differ
        // when a Browser tab size is scaled down to fit.
        const scale = tabs.device?.scale || 1
        const x = Number(args.x) * scale
        const y = Number(args.y) * scale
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
