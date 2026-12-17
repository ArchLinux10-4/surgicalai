export type RewriteResult = { prompt: string; expert: string; complete: boolean; reason: string; excerpts?: boolean }

// Only the provider's explicit success marker can authorize replacing a draft.
// An EOF, timeout, or broken frame must still return all preceding text.
export async function readRewrite(body: ReadableStream<Uint8Array>, onText?: () => void): Promise<RewriteResult> {
  const reader = body.getReader()
  let excerpts = false
  const decoder = new TextDecoder()
  let buffer = '', raw = '', reason = 'interrupted'
  try {
    for (;;) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      const lines = buffer.split('\n')
      buffer = done ? '' : lines.pop() ?? ''
      for (const line of lines) {
        if (!line.startsWith('data:')) continue
        const event = JSON.parse(line.slice(5))
        if (event.excerpts === true) excerpts = true
        if (typeof event.delta === 'string') {
          if (!raw && event.delta) onText?.()
          raw += event.delta
        }
        if (event.end) reason = event.end
      }
      if (done || reason !== 'interrupted') break
    }
  } catch {
    // The reader can reject after valid text, including on local cancellation.
    reason = 'interrupted'
  } finally {
    reader.releaseLock()
  }
  const header = raw.match(/^\s*Expert:[ \t]*([^\r\n]{1,40})(?:\r?\n|$)/u)
  const expert = header?.[1].trim() ?? ''
  const prompt = raw.slice(header?.[0].length ?? 0).trim()
  return { prompt, expert, complete: reason === 'complete' && !!expert && !!prompt, reason, ...(excerpts ? { excerpts } : {}) }
}
