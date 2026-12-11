import { create } from 'zustand'
import {
  subscribeBrowserAgentEvents,
  type BrowserAgentActionEvent,
  type BrowserAgentApprovalEvent,
} from '../lib/browserAgentEvents'
import { useBrowserStore } from './browserStore'

type State = {
  approval: BrowserAgentApprovalEvent | null
  last: BrowserAgentActionEvent | null
  setApproval: (slot: BrowserAgentApprovalEvent | null) => void
}

export const useBrowserAgentStore = create<State>((set) => ({
  approval: null,
  last: null,
  setApproval: (approval) => set({ approval }),
}))

let fade: number | undefined

subscribeBrowserAgentEvents((ev) => {
  if (ev.kind === 'approval') {
    useBrowserAgentStore.setState({ approval: ev })
    return
  }
  // An action event always follows a decision, so it also clears the card.
  useBrowserAgentStore.setState({ approval: null, last: ev })
  // In stream mode a local page can be shown in an iframe while the agent drives the
  // backend browser. Show the live view so the user sees what the agent does. setState,
  // not setViewMode, so the saved preference is not overwritten.
  if (useBrowserStore.getState().viewMode === 'preview') useBrowserStore.setState({ viewMode: 'stream' })
  window.clearTimeout(fade)
  fade = window.setTimeout(() => useBrowserAgentStore.setState({ last: null }), 10000)
})
