import { create } from 'zustand'
import {
  subscribeAppCaptureEvents,
  type AppCaptureApprovalEvent,
} from '../lib/appCaptureEvents'

type State = {
  approval: AppCaptureApprovalEvent | null
  setApproval: (slot: AppCaptureApprovalEvent | null) => void
}

export const useAppCaptureStore = create<State>((set) => ({
  approval: null,
  setApproval: (approval) => set({ approval }),
}))

subscribeAppCaptureEvents((ev) => {
  useAppCaptureStore.setState({ approval: ev })
})
