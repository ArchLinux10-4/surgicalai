/**
 * Reopen the session's last URL once, when the Browser panel opens on a blank tab.
 *
 * This used to run every time the address went blank, so opening a new tab navigated it straight
 * back to the last page. A blank tab the user opens later has to stay blank.
 */
export function nextRestore(
  kind: string,
  displayUrl: string,
  handled: boolean,
): { restore: boolean; handled: boolean } {
  if (handled || kind !== 'native') return { restore: false, handled }
  // The panel opened on a page that is already loaded: nothing to restore, now or for later blank tabs.
  if (displayUrl) return { restore: false, handled: true }
  return { restore: true, handled: true }
}
