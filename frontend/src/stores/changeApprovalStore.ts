import { create } from 'zustand'
import { subscribeChangeApprovalEvents, type ChangeApprovalEvent } from '../lib/changeApprovalEvents'

type State = {
  approval: ChangeApprovalEvent | null
  setApproval: (slot: ChangeApprovalEvent | null) => void
}

export const useChangeApprovalStore = create<State>((set) => ({
  approval: null,
  setApproval: (approval) => set({ approval }),
}))

subscribeChangeApprovalEvents((ev) => {
  useChangeApprovalStore.setState({ approval: ev })
})
