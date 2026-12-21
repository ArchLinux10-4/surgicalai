/**
 * Debug-log download without opening a browser window.
 *
 * Pure: every side effect (fetch, saving the blob) is injected so it can run
 * under node --test. The filename is built here because the hosted web build
 * calls another origin and Content-Disposition is not readable there.
 */

export interface DebugLogFilters {
  sessionId?: string
  userId?: string
  includeDebug?: boolean
}

export interface DebugLogDeps {
  fetch: (url: string, init: { headers: Record<string, string> }) => Promise<{
    ok: boolean
    status: number
    blob: () => Promise<Blob>
  }>
  baseUrl: string
  token: string | null | undefined
  save: (blob: Blob, filename: string) => void
}

/** Query string for the download endpoint. Never contains the auth token. */
export function debugLogQuery(filters: DebugLogFilters): string {
  const params = new URLSearchParams()
  const session = (filters.sessionId || '').trim()
  const user = (filters.userId || '').trim()
  if (session) params.set('session_id', session)
  if (user) params.set('user_id', user)
  if (filters.includeDebug) params.set('include_debug', '1')
  return params.toString()
}

/** Mirrors backend/routers/debug.py: surgical_debug[_<session8>][_u<user>].jsonl */
export function debugLogFilename(filters: DebugLogFilters): string {
  const session = (filters.sessionId || '').trim()
  const user = (filters.userId || '').trim()
  return `surgical_debug${session ? '_' + session.slice(0, 8) : ''}${user ? '_u' + user : ''}.jsonl`
}

export async function downloadDebugLog(
  deps: DebugLogDeps,
  filters: DebugLogFilters,
): Promise<{ filename: string }> {
  const query = debugLogQuery(filters)
  const url = `${deps.baseUrl}/debug/pipeline-log/download${query ? '?' + query : ''}`
  const headers: Record<string, string> = {}
  if (deps.token) headers.Authorization = `Bearer ${deps.token}`
  const res = await deps.fetch(url, { headers })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const filename = debugLogFilename(filters)
  deps.save(await res.blob(), filename)
  return { filename }
}
