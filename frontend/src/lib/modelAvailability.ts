export function missingModelNote(id: string, catalogIds: string[], hasOpenAIKey: boolean): string {
  if (!id || catalogIds.length === 0 || id.startsWith('ollama:') || catalogIds.includes(id)) return ''
  return /^(gpt-|o\d)/.test(id) && !hasOpenAIKey ? 'needs OpenAI key' : 'not available'
}
