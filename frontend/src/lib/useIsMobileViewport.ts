import { useEffect, useState } from 'react'

/** Same breakpoint as App.tsx (`max-width: 768px`). */
export function useIsMobileViewport() {
  const query = '(max-width: 768px)'
  const [mobile, setMobile] = useState(() => (
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia(query).matches
      : false
  ))
  useEffect(() => {
    const mq = window.matchMedia(query)
    const onChange = () => setMobile(mq.matches)
    onChange()
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return mobile
}
