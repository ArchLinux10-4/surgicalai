import test from 'node:test'
import assert from 'node:assert/strict'
import { AgentBrowser, AGENT_PARTITION, isLocalAgentUrl, lockDownSession, PROXY_CONFIG } from '../src/agentBrowser.mjs'
import { createCommandHandler } from '../src/commands.mjs'

test('only addresses on this computer, outside the service ports', () => {
  for (const url of ['http://localhost:3000/', 'http://127.0.0.1:5173/x', 'ws://[::1]:8080/', 'data:text/plain,hi', 'about:blank']) {
    assert.ok(isLocalAgentUrl(url), url)
  }
  for (const url of [
    'https://example.com/', 'http://192.168.1.2/', 'http://localhost.example.com/', 'http://169.254.169.254/',
    'http://localhost:18765/', 'http://127.0.0.1:47321/', 'ws://localhost:11434/', 'file:///etc/passwd', 'nonsense',
  ]) {
    assert.equal(isLocalAgentUrl(url), false, url)
  }
})

test('the agent session keeps nothing, proxies the outside into nothing and denies everything', async () => {
  assert.ok(!AGENT_PARTITION.startsWith('persist:'))
  let proxy
  let filter
  let permission
  await lockDownSession({
    setProxy: async (p) => { proxy = p },
    webRequest: { onBeforeRequest: (f) => { filter = f } },
    setPermissionRequestHandler: (h) => { permission = h },
    setPermissionCheckHandler: () => {},
    on: () => {},
  }, () => [18765])
  assert.deepEqual(proxy, PROXY_CONFIG)
  const cancelled = (url) => { let out; filter({ url }, (r) => { out = r.cancel }); return out }
  assert.equal(cancelled('https://example.com/a'), true)
  assert.equal(cancelled('http://localhost:3000/a'), false)
  let granted
  permission(null, 'media', (v) => { granted = v })
  assert.equal(granted, false)
})

test('a page outside this computer is refused before any window exists', async () => {
  const agent = new AgentBrowser({ BrowserWindow: null, session: null, blockedPorts: [9999] })
  await assert.rejects(agent.load('https://example.com'), /BLOCKED/)
  await assert.rejects(agent.load('http://localhost:9999'), /BLOCKED/)
})

test('agentLocal goes to the agent browser, never to the user tabs', async () => {
  const seen = []
  const handler = createCommandHandler({}, { run: async (args) => { seen.push(args.op); return {} } })
  await handler('agentLocal', { op: 'status' })
  assert.deepEqual(seen, ['status'])
  await assert.rejects(createCommandHandler({})('agentLocal', {}), /NOT_RUNNING/)
})
