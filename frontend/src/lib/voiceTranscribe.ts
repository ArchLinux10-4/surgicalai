import { API_BASE, getAuthToken } from '../api/client'

export async function transcribeAudio(blob: Blob): Promise<string> {
  const token = getAuthToken()
  const form = new FormData()
  form.append('file', blob, 'voice.webm')
  const res = await fetch(`${API_BASE}/voice/transcribe`, {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: form,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    const detail = body?.detail
    throw new Error(
      typeof detail === 'string' && detail.trim()
        ? detail
        : 'Voice transcription failed.',
    )
  }
  const data = await res.json()
  return data?.text ?? ''
}