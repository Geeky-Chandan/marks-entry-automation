import { HashRouter } from 'react-router-dom'

import { Toaster } from './components/ui/Feedback'
import { AppRoutes } from './router'

export function App() {
  return (
    <HashRouter>
      <AppRoutes />
      <Toaster />
    </HashRouter>
  )
}
