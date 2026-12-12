import { useAppStore } from '../stores/appStore'
import { useBrowserStore } from './browserStore'

/** Open the in-app Browser on `url` after BrowserTab finishes starting.

Opening the Browser clears the active plan tab and replaces the chat view.
The user comes back with the Chat tab.
*/
export function openBrowserTo(url: string, sessionId: string | null) {
  if (!url) return
  const browser = useBrowserStore.getState()
  browser.rememberUrl(sessionId, url)
  browser.setPendingNavigate({ url, nonce: Date.now() })
  useAppStore.getState().setBrowserOpen(true)
}
