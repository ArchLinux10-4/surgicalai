/** Per-line tint. Multi-line strings and block comments are not tracked across rows. */

export type SyntaxKind = 'plain' | 'keyword' | 'string' | 'number' | 'comment'

export interface SyntaxToken {
  kind: SyntaxKind
  text: string
}

type Lang = 'js' | 'py' | 'css' | 'json' | 'md' | 'html' | 'plain'

const JS_KEYWORDS = new Set('const let var function return if else for while class import export from new async await of in typeof instanceof break continue switch case default try catch throw'.split(' '))
const PY_KEYWORDS = new Set('def class return if elif else for while import from as with try except finally lambda pass yield async await in not and or break continue raise'.split(' '))
const CSS_KEYWORDS = new Set('import media keyframes'.split(' '))

function language(filename: string): Lang {
  const ext = filename.split('.').pop()?.toLowerCase() || ''
  if (ext === 'py') return 'py'
  if (ext === 'css' || ext === 'scss') return 'css'
  if (ext === 'json') return 'json'
  if (ext === 'md' || ext === 'mdx') return 'md'
  if (ext === 'html' || ext === 'htm') return 'html'
  if (['js', 'jsx', 'ts', 'tsx', 'mjs', 'cjs'].includes(ext)) return 'js'
  return 'plain'
}

function push(out: SyntaxToken[], kind: SyntaxKind, text: string) {
  if (!text) return
  const prev = out[out.length - 1]
  if (prev && prev.kind === kind) prev.text += text
  else out.push({ kind, text })
}

export function tokenizeLine(line: string, filename: string): SyntaxToken[] {
  const lang = language(filename)
  if (lang === 'plain' || lang === 'md') return [{ kind: 'plain', text: line }]
  const keywords = lang === 'py' ? PY_KEYWORDS : lang === 'css' ? CSS_KEYWORDS : lang === 'json' ? new Set<string>() : JS_KEYWORDS
  const out: SyntaxToken[] = []
  let i = 0
  while (i < line.length) {
    const rest = line.slice(i)
    if (lang !== 'json' && lang !== 'css' && rest.startsWith('//')) {
      push(out, 'comment', rest)
      break
    }
    if (lang === 'py' && rest.startsWith('#')) {
      push(out, 'comment', rest)
      break
    }
    const quote = rest[0] === '"' || rest[0] === "'" || rest[0] === '`' ? rest[0] : ''
    if (quote) {
      let j = 1
      while (j < rest.length) {
        if (rest[j] === '\\') { j += 2; continue }
        if (rest[j] === quote) { j += 1; break }
        j += 1
      }
      push(out, 'string', rest.slice(0, j))
      i += j
      continue
    }
    const num = /^-?\d+(?:\.\d+)?/.exec(rest)
    if (num && (i === 0 || /[^\w$]/.test(line[i - 1] || ''))) {
      push(out, 'number', num[0])
      i += num[0].length
      continue
    }
    const word = /^[A-Za-z_$][\w$]*/.exec(rest)
    if (word) {
      push(out, keywords.has(word[0]) ? 'keyword' : 'plain', word[0])
      i += word[0].length
      continue
    }
    push(out, 'plain', rest[0])
    i += 1
  }
  return out.length ? out : [{ kind: 'plain', text: '' }]
}
