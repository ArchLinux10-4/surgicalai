import React from 'react'
import ReactDOM from 'react-dom/client'
import './index.css'
import App from './App'
import { AppErrorBoundary } from './components/AppErrorBoundary'
import { BootBeacon } from './components/BootBeacon'
import { installStaleApprovalCleanup } from './lib/installStaleApprovalCleanup'
import { clientLog } from './lib/clientLog'
import { createClientErrorReporter } from './lib/clientErrorReporter'

installStaleApprovalCleanup()

// Unhandled browser errors reach the exportable log (rate-limited and de-duplicated).
const reportClientError = createClientErrorReporter({
  report: (info) => clientLog('client_unhandled_error', { ...info }),
  now: () => Date.now(),
})
window.addEventListener('error', (e) => {
  reportClientError({ kind: 'error', message: e.message, source: e.filename, line: e.lineno })
})
window.addEventListener('unhandledrejection', (e) => {
  const reason: any = e.reason
  reportClientError({ kind: 'unhandledrejection', message: String(reason?.message || reason || 'rejected') })
})

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AppErrorBoundary>
      <App />
      <BootBeacon />
    </AppErrorBoundary>
  </React.StrictMode>
)
