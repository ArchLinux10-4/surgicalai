import { createAgentCommands } from './agentCommands.mjs'

export function createCommandHandler(tabs, agentBrowser = null) {
  const agent = createAgentCommands(tabs)
  return async (cmd, args) => {
    switch (cmd) {
      case 'configure':
        tabs.configure(args)
        return {}
      case 'setBrowserUser':
        tabs.setBrowserUser(args.user_id ?? null)
        return {}
      case 'navigate':
        tabs.navigate(args.url)
        return {}
      case 'back':
        tabs.back()
        return {}
      case 'forward':
        tabs.forward()
        return {}
      case 'reload':
        tabs.reload(!!args.hard)
        return {}
      case 'hardReload':
        return (await tabs.hardReload()) || {}
      case 'stop':
        tabs.stop()
        return {}
      case 'newTab':
        tabs.newTab(args.url || 'about:blank')
        return {}
      case 'switchTab':
        tabs.switchTab(Number(args.index))
        return {}
      case 'closeTab':
        tabs.closeTab(Number(args.index))
        return {}
      case 'setPick':
        await tabs.setPick(!!args.on)
        return {}
      case 'evaluate':
        return { value: await tabs.evaluate(args.expression, args.tab ?? tabs.active) }
      case 'capture':
        return tabs.capture(args)
      case 'agentLocal':
        if (!agentBrowser) throw new Error('NOT_RUNNING')
        return agentBrowser.run(args)
      default: {
        const run = agent.get(cmd)
        if (run) return run(args)
        throw new Error(`Unknown command: ${cmd}`)
      }
    }
  }
}