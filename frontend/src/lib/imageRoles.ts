export type EditTarget = number | 'none'

export interface RoleImage {
  base64: string
  mime: string
  name?: string
  width?: number
  height?: number
}

function imageNums(from: number, to: number): string {
  if (from > to) return ''
  if (from === to) return `Image ${from}`
  if (to === from + 1) return `Image ${from} and Image ${to}`
  const parts = Array.from({ length: to - from + 1 }, (_, i) => `Image ${from + i}`)
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`
}

export function clampTarget(target: EditTarget, count: number): EditTarget {
  if (count === 0) return 0
  if (target === 'none') return 'none'
  return Math.min(Math.max(target, 0), count - 1)
}

export function orderForSend<T>(images: T[], target: EditTarget): T[] {
  if (target === 'none' || images.length === 0) return images.slice()
  const t = clampTarget(target, images.length) as number
  return [images[t], ...images.filter((_, i) => i !== t)]
}

export function buildRoleHint(count: number, target: EditTarget): string {
  if (count === 0) return ''
  if (target === 'none') {
    return `Use ${imageNums(1, count)} only as ${count === 1 ? 'a reference' : 'references'}. Draw a new image; do not edit ${count === 1 ? 'it' : 'any of them'}.`
  }
  if (count === 1) return ''
  return `Edit Image 1. Use ${imageNums(2, count)} only as references; do not edit them.`
}

export function nextTargetAfterRemove(
  target: EditTarget,
  removed: number,
  newCount: number,
): EditTarget {
  if (newCount === 0) return 0
  if (target === 'none') return 'none'
  if (removed === target) return 0
  return removed < target ? (target - 1) : target
}

export function sentOrderLabels(
  images: RoleImage[],
  target: EditTarget,
): { label: string; name: string; role: 'edit' | 'reference' }[] {
  const ordered = orderForSend(images, target)
  const hasEdit = target !== 'none' && images.length > 0
  return ordered.map((img, i) => ({
    label: `Image ${i + 1}`,
    name: img.name || `upload ${i + 1}`,
    role: hasEdit && i === 0 ? 'edit' : 'reference',
  }))
}