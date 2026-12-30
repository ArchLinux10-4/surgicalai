import { useAppStore } from '../stores/appStore'
import { isOfflineSettings } from './offlineMode'

export function useOffline(): boolean {
  return useAppStore((s) => isOfflineSettings(s.settings))
}
