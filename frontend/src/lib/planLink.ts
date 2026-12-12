/** Relative plan links. react-markdown drops unknown URL schemes, so this stays a hash. */

const PLAN_HREF = /^#plan\/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$/

export function planLinkHref(id: string): string {
  return `#plan/${id}`
}

export function parsePlanLink(href: string | null | undefined): string | null {
  if (!href) return null
  const match = PLAN_HREF.exec(href.trim())
  return match ? match[1] : null
}
