/** Decide whether BrowserTab should navigate to a URL queued before it finished starting. */
export function takePending(
  started: boolean,
  pending: { url: string; nonce: number } | null,
  lastNonce: number,
): string | null {
  if (!started || !pending) return null
  if (!pending.url) return null
  if (pending.nonce === lastNonce) return null
  return pending.url
}
