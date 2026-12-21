/// <reference types="vite/client" />
import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './shell/App'
import { installClientDiagnostics } from './diagnostics/client'
import './shell/shell.css'

const removeDiagnostics = installClientDiagnostics()
if (import.meta.hot) import.meta.hot.dispose(removeDiagnostics)

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
