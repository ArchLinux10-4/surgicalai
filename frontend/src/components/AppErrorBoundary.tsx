import React from 'react'
import { clientLog } from '../lib/clientLog'

type State = { error: Error | null }

export class AppErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error) {
    const message = String(error?.message || error)
    clientLog('app_error_boundary', { message: message.slice(0, 200) })
    globalThis.surgicalDesktop?.bootFailed?.(message)
  }

  private reload = () => {
    window.location.reload()
  }

  private copyError = async () => {
    const text = this.state.error?.stack || this.state.error?.message || 'Unknown error'
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      /* ignore */
    }
  }

  private checkUpdates = () => {
    void globalThis.surgicalDesktop?.checkForUpdates?.()
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    const desktop = globalThis.surgicalDesktop
    return (
      <div
        data-testid="app-crashed"
        className="min-h-screen bg-[#0d1117] text-[#e6edf3] flex items-center justify-center p-8"
      >
        <div className="max-w-lg space-y-4 text-center">
          <h1 className="text-xl font-semibold">SurgicalAI hit an error</h1>
          <p className="text-sm text-[#8b949e] break-words">{error.message}</p>
          <div className="flex flex-wrap gap-2 justify-center">
            <button
              type="button"
              className="px-4 py-2 rounded-md bg-[#238636] text-white text-sm"
              onClick={this.reload}
            >
              Reload
            </button>
            <button
              type="button"
              className="px-4 py-2 rounded-md bg-[#21262d] border border-[#30363d] text-sm"
              onClick={this.copyError}
            >
              Copy error
            </button>
            {desktop?.checkForUpdates ? (
              <button
                type="button"
                className="px-4 py-2 rounded-md bg-[#21262d] border border-[#30363d] text-sm"
                onClick={this.checkUpdates}
              >
                Check for Updates
              </button>
            ) : null}
          </div>
        </div>
      </div>
    )
  }
}