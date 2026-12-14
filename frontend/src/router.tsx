import type { ReactElement } from 'react'
import { Navigate, Route, Routes, useLocation, useParams } from 'react-router-dom'

import { AuditLogsPage } from './pages/AuditLogs'
import { AutomationConsolePage } from './pages/AutomationConsole'
import { AutomationRunPage } from './pages/AutomationRun'
import { DashboardPage } from './pages/Dashboard'
import { LandingPage } from './pages/Landing'
import { LoginPage } from './pages/Login'
import { MasterDataPage } from './pages/MasterData'
import { MatchingPage } from './pages/Matching'
import { PortalProfilesPage } from './pages/PortalProfiles'
import { ReportPage } from './pages/Report'
import { SettingsPage } from './pages/Settings'
import { UploadPage } from './pages/Upload'
import { ValidationPage } from './pages/Validation'
import { VerificationPage } from './pages/Verification'
import { useAuthStore } from './stores/authStore'

function RequireAuth({ children }: { children: ReactElement }) {
  const token = useAuthStore((state) => state.token)
  const location = useLocation()
  if (!token) {
    return <Navigate to="/login" state={{ from: location.pathname }} replace />
  }
  return children
}

/**
 * Resume, Retry and "Run live submission" navigate from one run to another
 * on the same route. Keying the page on the run id gives every run a fresh
 * page (selected screenshot, filters, launch options), instead of carrying
 * the previous run's state over.
 */
function AutomationRunRoute() {
  const { runId } = useParams()
  return <AutomationRunPage key={runId} />
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="/login" element={<LoginPage />} />

      <Route path="/dashboard" element={<RequireAuth><DashboardPage /></RequireAuth>} />
      <Route path="/automation" element={<RequireAuth><AutomationConsolePage /></RequireAuth>} />
      <Route
        path="/portal-profiles"
        element={<RequireAuth><PortalProfilesPage /></RequireAuth>}
      />
      <Route path="/upload" element={<RequireAuth><UploadPage /></RequireAuth>} />
      <Route
        path="/batch/:batchId/validation"
        element={<RequireAuth><ValidationPage /></RequireAuth>}
      />
      <Route
        path="/batch/:batchId/matching"
        element={<RequireAuth><MatchingPage /></RequireAuth>}
      />
      <Route
        path="/batch/:batchId/verify"
        element={<RequireAuth><VerificationPage /></RequireAuth>}
      />
      <Route
        path="/batch/:batchId/run/:runId"
        element={<RequireAuth><AutomationRunRoute /></RequireAuth>}
      />
      <Route
        path="/batch/:batchId/report"
        element={<RequireAuth><ReportPage /></RequireAuth>}
      />
      <Route path="/master-data" element={<RequireAuth><MasterDataPage /></RequireAuth>} />
      <Route path="/audit" element={<RequireAuth><AuditLogsPage /></RequireAuth>} />
      <Route path="/settings" element={<RequireAuth><SettingsPage /></RequireAuth>} />

      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  )
}
