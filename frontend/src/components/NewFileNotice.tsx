import { newFileNotice } from '../lib/newFileNotice'

/** Why the reviewer warned about, blocked or skipped a new file. */
export function NewFileNotice({ qa, className }: { qa: unknown; className: string }) {
  const notice = newFileNotice(qa)
  if (!notice) return null
  return (
    <div role="status" className={`${className} text-xs break-words [overflow-wrap:anywhere] ${
      notice.tone === 'danger' ? 'text-danger' : 'text-amber-600 dark:text-amber-400'}`}>
      <p>{notice.text}</p>
      {notice.findings.length > 0 && (
        <ul className="mt-1 list-disc pl-4 space-y-0.5">
          {notice.findings.map(finding => <li key={finding}>{finding}</li>)}
        </ul>
      )}
      {notice.more > 0 && <p className="mt-1">and {notice.more} more</p>}
    </div>
  )
}
