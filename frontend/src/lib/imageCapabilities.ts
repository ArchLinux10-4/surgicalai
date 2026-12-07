export const DEFAULT_IMAGE_MODEL = 'gpt-image-2'
const BASE_Q = ['auto', 'low', 'medium', 'high'] as const
const TOP_Q = ['auto', 'low', 'medium', 'high', 'xhigh', 'max'] as const

export interface ImageModelInfo {
  id: string
  label: string
  qualities: readonly string[]
  complexity: boolean
}

/** Short copy for the Image model help popover in Image Studio. */
export const IMAGE_MODEL_HELP: readonly { name: string; summary: string }[] = [
  {
    name: 'GPT Image 2 (default)',
    summary: 'The safe everyday choice. Standard quality (up to High). No XHigh/Max or Complexity.',
  },
  {
    name: 'GPT Image 2.5 Flare',
    summary: 'Newer and faster. Supports XHigh and Max quality.',
  },
  {
    name: 'GPT Image 2.5 Sunburst',
    summary: 'Newer, tuned for stronger / more precise output (especially edits). XHigh/Max too.',
  },
  {
    name: 'GPT Image 2.6 Flare',
    summary: 'Latest fast line. XHigh/Max plus Complexity (low/medium/high).',
  },
  {
    name: 'GPT Image 2.6 Sunburst',
    summary: 'Latest edit-focused line. Same top qualities + Complexity when you want finer control.',
  },
]

export const IMAGE_MODELS: readonly ImageModelInfo[] = [
  { id: 'gpt-image-2', label: 'GPT Image 2 (default)', qualities: BASE_Q, complexity: false },
  { id: 'gpt-image-2.6-flare', label: 'GPT Image 2.6 Flare (fast)', qualities: TOP_Q, complexity: true },
  { id: 'gpt-image-2.6-sunburst', label: 'GPT Image 2.6 Sunburst (precise edits)', qualities: TOP_Q, complexity: true },
  { id: 'gpt-image-2.5-flare', label: 'GPT Image 2.5 Flare', qualities: TOP_Q, complexity: false },
  { id: 'gpt-image-2.5-sunburst', label: 'GPT Image 2.5 Sunburst', qualities: TOP_Q, complexity: false },
]

export const qualitiesFor = (model: string): readonly string[] =>
  (IMAGE_MODELS.find(m => m.id === model) ?? IMAGE_MODELS[0]).qualities

export const supportsComplexity = (model: string): boolean =>
  (IMAGE_MODELS.find(m => m.id === model) ?? IMAGE_MODELS[0]).complexity

export const SIZE_GROUPS = [
  {
    label: 'Smart',
    options: [
      { value: 'auto', label: 'Auto' },
      { value: 'match', label: 'Match upload (keep aspect ratio)' },
    ],
  },
  {
    label: 'Standard',
    options: [
      { value: '1024x1024', label: 'Square (1024×1024)' },
      { value: '1536x1024', label: 'Landscape (1536×1024)' },
      { value: '1024x1536', label: 'Portrait (1024×1536)' },
    ],
  },
  {
    label: '2K',
    options: [
      { value: '2048x2048', label: 'Large Square (2048×2048)' },
      { value: '2048x1152', label: '2K Landscape 16:9 (2048×1152)' },
      { value: '1152x2048', label: '2K Portrait 9:16 (1152×2048)' },
    ],
  },
  {
    label: '4K (experimental, slow)',
    options: [
      { value: '3840x2160', label: '4K Landscape (3840×2160)' },
      { value: '2160x3840', label: '4K Portrait (2160×3840)' },
    ],
  },
] as const

export function isExperimentalSize(size: string): boolean {
  const m = /^(\d+)x(\d+)$/.exec(size)
  if (!m) return false
  const w = Number(m[1])
  const h = Number(m[2])
  return w * h > 2560 * 1440 && Math.max(w, h) >= 3840
}