import { useCallback, useEffect, useRef, useState } from 'react'
import { distanceFromBottom, nextPinned, shouldShowJump } from './scrollFollow'

export function useStickToBottom() {
  const scrollElRef = useRef<HTMLElement | null>(null)
  const [scrollEl, setScrollEl] = useState<HTMLElement | null>(null)
  const [contentEl, setContentEl] = useState<HTMLElement | null>(null)
  const pinnedRef = useRef(true)
  const prevTopRef = useRef(0)
  const [showJump, setShowJump] = useState(false)

  const scrollRef = useCallback((el: HTMLElement | null) => {
    scrollElRef.current = el
    setScrollEl(el)
  }, [])
  const contentRef = useCallback((el: HTMLElement | null) => setContentEl(el), [])

  const scrollToEnd = useCallback(() => {
    const el = scrollElRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [])

  const repin = useCallback(() => {
    pinnedRef.current = true
    setShowJump(false)
    scrollToEnd()
  }, [scrollToEnd])

  useEffect(() => {
    if (scrollEl) pinnedRef.current = true
  }, [scrollEl])

  useEffect(() => {
    if (!scrollEl) return
    const el = scrollEl
    prevTopRef.current = el.scrollTop
    const syncJump = () => {
      const next = shouldShowJump(pinnedRef.current, distanceFromBottom(el))
      setShowJump((prev) => (prev === next ? prev : next))
    }
    const onScroll = () => {
      pinnedRef.current = nextPinned({
        scrollTop: el.scrollTop,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
        pinned: pinnedRef.current,
        prevTop: prevTopRef.current,
      })
      prevTopRef.current = el.scrollTop
      syncJump()
    }
    const onResize = () => {
      if (pinnedRef.current) scrollToEnd()
      syncJump()
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    const observer = new ResizeObserver(onResize)
    observer.observe(el)
    if (contentEl) observer.observe(contentEl)
    onResize()
    return () => {
      el.removeEventListener('scroll', onScroll)
      observer.disconnect()
    }
  }, [scrollEl, contentEl, scrollToEnd])

  return { scrollRef, contentRef, showJump, repin }
}