export type AnsiSegment = { text: string; className?: string }

const FG: Record<number, string> = {
  30: 'text-[#767676]', 31: 'text-[#cc5555]', 32: 'text-[#55cc55]', 33: 'text-[#cccc55]',
  34: 'text-[#5555cc]', 35: 'text-[#cc55cc]', 36: 'text-[#55cccc]', 37: 'text-[#cccccc]',
  90: 'text-[#767676]', 91: 'text-[#ff6e6e]', 92: 'text-[#6eff6e]', 93: 'text-[#ffff6e]',
  94: 'text-[#6e9eff]', 95: 'text-[#ff6eff]', 96: 'text-[#6effff]', 97: 'text-[#ffffff]',
}

export function parseAnsi(raw: string): AnsiSegment[] {
  const out: AnsiSegment[] = []
  let i = 0
  let bold = false
  let fg = ''
  let buf = ''
  const flush = () => {
    if (!buf) return
    const className = [bold ? 'font-semibold' : '', fg].filter(Boolean).join(' ')
    out.push({ text: buf, className: className || undefined })
    buf = ''
  }
  while (i < raw.length) {
    if (raw[i] === '\r') {
      const last = out[out.length - 1]
      if (last?.text.includes('\n') === false) {
        out.length = Math.max(0, out.length - 1)
        buf = ''
      }
      i += 1
      continue
    }
    if (raw[i] === '\x1b' && raw[i + 1] === '[') {
      flush()
      const end = raw.indexOf('m', i + 2)
      if (end < 0) break
      const codes = raw.slice(i + 2, end).split(';').map(n => parseInt(n, 10)).filter(n => !Number.isNaN(n))
      for (const code of codes) {
        if (code === 0) { bold = false; fg = '' }
        else if (code === 1) bold = true
        else if (FG[code]) fg = FG[code]
      }
      i = end + 1
      continue
    }
    if (raw[i] === '\x1b') {
      const end = raw.indexOf('\x07', i + 1)
      i = end >= 0 ? end + 1 : i + 1
      continue
    }
    buf += raw[i]
    i += 1
  }
  flush()
  return out
}

export function stripAnsi(raw: string): string {
  return raw.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '').replace(/\x1b\].*?(\x07|\x1b\\)/gs, '')
}