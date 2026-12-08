import React from 'react'
import ReactDOM from 'react-dom/client'
import './index.css'
import App from './App'
import { AppErrorBoundary } from './components/AppErrorBoundary'
import { BootBeacon } from './components/BootBeacon'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AppErrorBoundary>
      <App />
      <BootBeacon />
    </AppErrorBoundary>
  </React.StrictMode>
)
