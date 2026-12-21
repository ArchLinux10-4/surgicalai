/**
 * Rate-limited, de-duplicated reporter for unhandled browser errors.
 * Side effects are injected (report, clock) so it runs under node --test.
 */

export interface ClientErrorInfo {
  kind: string
  message: string
  source?: string
  line?: number
}

export interface ReporterDeps {
  report: (info: ClientErrorInfo) => void
  now: () => number
  max?: number
  windowMs?: number
}

export function basename(path: string | undefined): string {
  if (!path) return ''
  const clean = path.split('?')[0].split('#')[0]
  return clean.split(/[\\/]/).pop() || ''
}

export function createClientErrorReporter(deps: ReporterDeps) {
  const max = deps.max ?? 5
  const windowMs = deps.windowMs ?? 60_000
  const stamps: number[] = []
  const seen = new Set<string>()
  return function handle(info: ClientErrorInfo): boolean {
    const message = String(info.message || '').slice(0, 200)
    if (!message) return false
    const t = deps.now()
    while (stamps.length && t - stamps[0] > windowMs) stamps.shift()
    if (stamps.length >= max) return false
    const key = `${info.kind}:${message}`
    if (seen.has(key)) return false
    seen.add(key)
    stamps.push(t)
    deps.report({ ...info, message, source: basename(info.source) })
    return true
  }
}
