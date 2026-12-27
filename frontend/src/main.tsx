import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './styles/globals.css'
import './styles/theme.css'
import { isTauri } from '@tauri-apps/api/core'
import SetupWizard from './pages/SetupWizard'

function DesktopRoot() {
  const [setupComplete, setSetupComplete] = React.useState(false)
  return setupComplete && localStorage.getItem('desktop_setup_complete') === 'true'
    ? <App />
    : <SetupWizard onComplete={() => setSetupComplete(true)} />
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isTauri() ? <DesktopRoot /> : <App />}
  </React.StrictMode>,
)
