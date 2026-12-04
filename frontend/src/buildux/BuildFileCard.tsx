import React, { useEffect, useMemo, useRef, useState } from 'react'
import { liveCardToHunks } from './hunks.ts'
import { pairChangeBlocks, type IntraSpan } from './intraline.ts'
import { tokenizeLine } from './syntax.ts'
import { FileGlyph, middleTruncate } from './FileGlyph.tsx'
import type { BuildCard, BuildHunk, HunkRow } from './types.ts'
import './build.css'

const KIND_CLASS: Record<string, string> = {
  keyword: 'bld-kw',
  string: 'bld-str',
  number: 'bld-num',
  comment: 'bld-cmt',
  plain: '',
}

function hunksFor(card: BuildCard): BuildHunk[] {
  if (card.live && (card.status === 'writing' || card.hunks.length === 0)) {
    return liveCardToHunks({
      mode: card.live.mode,
      status: card.status,
      original: card.live.original,
      oldCode: card.live.oldCode,
      newCode: card.live.newCode,
      startLine: card.live.startLine,
    }, card.filename.endsWith('.py') ? 3 : 2)
  }
  return card.hunks
}

function renderCode(text: string, spans: IntraSpan[] | undefined, filename: string) {
  const tokens = (slice: string, keyBase: string) => tokenizeLine(slice, filename).map((token, index) => (
    <span key={`${keyBase}-${index}`} className={KIND_CLASS[token.kind]}>{token.text}</span>
  ))
  if (!spans?.length) return tokens(text, 't')
  const points = [0, ...spans.flatMap((span) => [span.start, span.end]), text.length]
  const cuts = [...new Set(points)].filter((point) => point >= 0 && point <= text.length).sort((a, b) => a - b)
  return cuts.slice(0, -1).map((start, index) => {
    const end = cuts[index + 1]
    const hot = spans.some((span) => start >= span.start && end <= span.end)
    const inner = tokens(text.slice(start, end), String(start))
    return hot
      ? <mark key={start} className="bld-intra">{inner}</mark>
      : <span key={start}>{inner}</span>
  })
}

function DiffRows({ rows, filename, writing, caretAt }: { rows: HunkRow[]; filename: string; writing: boolean; caretAt: number }) {
  const spans = useMemo(() => pairChangeBlocks(rows), [rows])
  return (
    <>
      {rows.map((row, index) => {
        if (row.elide) {
          return <div key={`e-${index}`} className="px-3 text-center text-[11px] text-muted" aria-hidden>⋯ {row.elide} unchanged lines</div>
        }
        const sign = row.t === 'add' ? '+' : row.t === 'del' ? '−' : ' '
        return (
          <div key={index} className={`bld-row bld-row-${row.t} flex min-w-full`} aria-hidden>
            <span className="bld-gutter w-9 shrink-0 select-none pr-2 text-right">{row.n ?? row.o ?? '·'}</span>
            <span className={`w-4 shrink-0 select-none bld-sign-${row.t}`}>{sign}</span>
            <span className="whitespace-pre pr-3">
              {renderCode(row.x, spans.get(index), filename)}
              {writing && index === caretAt ? <span className="bld-caret" /> : null}
            </span>
          </div>
        )
      })}
    </>
  )
}

function BuildFileCardView({ card }: { card: BuildCard }) {
  const hunks = useMemo(() => hunksFor(card), [card])
  const hunk = hunks[0]
  const rows = hunk?.rows || []
  const limit = card.kind === 'new_file' ? 12 : 8
  const [expanded, setExpanded] = useState(false)
  const scroller = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const writing = card.status === 'writing'
  const dropped = card.status === 'dropped'
  const visible = expanded || rows.length <= limit ? rows : (writing ? rows.slice(rows.length - limit) : rows.slice(0, limit))
  const hidden = rows.length - visible.length
  let caretAt = -1
  if (writing) {
    for (let i = visible.length - 1; i >= 0; i--) {
      if (visible[i].t === 'add') { caretAt = i; break }
    }
  }
  const added = card.added
  const removed = card.removed
  const name = middleTruncate(card.filename)

  useEffect(() => {
    const el = scroller.current
    if (!el || !stick.current || !writing) return
    el.scrollTop = el.scrollHeight
  }, [card.live?.newCode, card.live?.oldCode, writing, visible.length])

  const label = `Edited ${name}${added ? `, ${added} line${added === 1 ? '' : 's'} added` : ''}${removed ? `, ${removed} removed` : ''}`

  return (
    <section className="bld-card bld-enter my-2 overflow-hidden rounded-xl" style={{ opacity: dropped ? 0.55 : 1 }} role="group" aria-label={label}>
      <div className="flex min-h-[44px] items-center gap-2 border-b border-border/50 px-3 py-1.5 text-[13px]">
        <FileGlyph filename={card.filename} />
        <span className={`min-w-0 truncate font-medium text-ink ${dropped ? 'line-through' : ''}`} title={card.filename}>{name}</span>
        {card.symbol ? <span className="truncate text-[11px] text-muted">{card.symbol}</span> : null}
        <span className="ml-auto shrink-0 font-mono text-[12px]">
          {added > 0 ? <span className="text-success">+{added}</span> : null}
          {added > 0 && removed > 0 ? ' ' : null}
          {removed > 0 ? <span className="text-danger">−{removed}</span> : null}
          {added === 0 && removed === 0 && !writing ? <span className="text-muted">+0</span> : null}
        </span>
        <span
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${writing ? 'animate-pulse bg-accent' : dropped ? 'bg-muted' : 'bg-success'}`}
          title={writing ? 'Writing' : dropped ? 'Dropped' : 'Done'}
        />
      </div>
      <div
        ref={scroller}
        className={`bld-code overflow-x-auto overflow-y-auto text-[12px] leading-5 ${expanded ? 'max-h-80' : ''} ${!expanded && hidden > 0 && !writing ? 'bld-fade max-h-40' : 'max-h-64'}`}
        onScroll={(event) => {
          const el = event.currentTarget
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 28
        }}
      >
        <DiffRows rows={visible} filename={card.filename} writing={writing} caretAt={caretAt} />
        {visible.length === 0 && writing ? <div className="px-3"><span className="bld-caret" /></div> : null}
      </div>
      {hidden > 0 && !writing ? (
        <button
          type="button"
          className="w-full border-t border-border/50 px-3 py-1 text-left text-[11px] text-muted hover:text-ink"
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? 'Show fewer lines' : `Show ${hidden} more lines`}
        </button>
      ) : null}
    </section>
  )
}

export const BuildFileCard = React.memo(BuildFileCardView)
