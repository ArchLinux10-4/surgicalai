import { API_BASE, getAuthToken } from '../api/client'

const EXT_BY_TYPE: Record<string, string> = {
  'audio/webm': 'webm',
  'video/webm': 'webm',
  'audio/mp4': 'mp4',
  'audio/mpeg': 'mp3',
  'audio/wav': 'wav',
  'audio/x-wav': 'wav',
  'audio/ogg': 'ogg',
}

function voiceFilename(blob: Blob): string {
  const base = blob.type.split(';')[0].trim().toLowerCase()
  const ext = EXT_BY_TYPE[base] ?? 'webm'
  return `voice.${ext}`
}

export async function transcribeAudio(blob: Blob): Promise<string> {
  const token = getAuthToken()
  const form = new FormData()
  form.append('file', blob, voiceFilename(blob))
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