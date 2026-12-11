import { request } from '../api/client'

export type AgentSettings = { enabled: boolean; allowed_hosts: string[] }

export const browserAgentApi = {
  settings: () => request<AgentSettings>('/browser-agent/settings'),
  save: (body: Partial<AgentSettings>) =>
    request<AgentSettings>('/browser-agent/settings', { method: 'PUT', body: JSON.stringify(body) }),
  stop: (sessionId: string) =>
    request<{ ok: boolean }>('/browser-agent/stop', { method: 'POST', body: JSON.stringify({ session_id: sessionId }) }),
}
