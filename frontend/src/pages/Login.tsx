import { AlertCircle, ArrowRight, Lock } from 'lucide-react'
import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'

import { errorMessage } from '../api/client'
import { login } from '../api/endpoints'
import { Button } from '../components/ui/Button'
import { Input, Label } from '../components/ui/Field'
import { useBranding, useDemoAccounts } from '../hooks/queries'
import { useAuthStore } from '../stores/authStore'

export function LoginPage() {
  const token = useAuthStore((state) => state.token)
  const signIn = useAuthStore((state) => state.signIn)
  const navigate = useNavigate()
  const { data: brand } = useBranding()
  // Sign-in shortcuts come from the server and exist only when it runs with
  // demo data (SEED_DEMO_DATA). A production deployment returns none.
  const { data: demoAccounts = [] } = useDemoAccounts()

  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  if (token) return <Navigate to="/dashboard" replace />

  const submit = async () => {
    if (!email.trim() || !password) {
      setError('Enter both your email and password.')
      return
    }
    setBusy(true)
    setError('')
    try {
      const result = await login(email.trim(), password)
      signIn(result.token, result.user)
      navigate('/dashboard')
    } catch (caught) {
      setError(errorMessage(caught, 'Sign in failed.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-2">
      <div className="hidden flex-col justify-between bg-ink p-10 text-white lg:flex">
        <Link to="/" className="flex items-center gap-3">
          <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-white p-1">
            <img src={brand?.logo_url ?? '/logo.png'} alt="" aria-hidden className="h-full w-full object-contain" />
          </span>
          <span className="min-w-0">
            <span className="block text-[14px] font-semibold leading-tight">
              {brand?.short_name ?? 'Marks Entry'}
            </span>
            <span className="block font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">
              Marks Entry &amp; Verification
            </span>
          </span>
        </Link>
        <div>
          <h1 className="max-w-md text-[2rem] font-semibold leading-tight">
            Marks reach the portal only after a person says so.
          </h1>
          <p className="mt-4 max-w-md text-[14px] leading-relaxed text-ink-300">
            Every upload, correction, match decision, approval and portal keystroke is written
            to an audit log with the record before and after the change.
          </p>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.16em] text-ink-300">
          {brand?.campus ?? 'Smart India Hackathon 2026'}
        </p>
      </div>

      <div className="flex items-center justify-center bg-paper px-5 py-12">
        <div className="w-full max-w-sm">
          <div className="mb-7">
            <h2 className="text-[20px] font-semibold text-ink">Sign in</h2>
            <p className="mt-1 text-[13px] text-ink-500">
              Use the account issued by your exam cell.
              {demoAccounts.length > 0 ? ' Demo accounts are listed below.' : ''}
            </p>
          </div>

          {error ? (
            <div className="mb-4 flex gap-2 rounded-md border border-bad/30 bg-bad-bg px-3 py-2.5 text-[13px] text-bad">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              <span>{error}</span>
            </div>
          ) : null}

          <div className="space-y-4">
            <div>
              <Label htmlFor="email">Institute email</Label>
              <Input
                id="email"
                type="email"
                autoComplete="username"
                value={email}
                placeholder="name@institute.edu"
                onChange={(event) => setEmail(event.target.value)}
                onKeyDown={(event) => { if (event.key === 'Enter') void submit() }}
              />
            </div>
            <div>
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                onKeyDown={(event) => { if (event.key === 'Enter') void submit() }}
              />
            </div>
            <Button
              variant="primary"
              className="w-full"
              loading={busy}
              icon={<ArrowRight className="h-4 w-4" />}
              onClick={() => void submit()}
            >
              Sign in
            </Button>
          </div>

          {demoAccounts.length > 0 ? (
          <div className="mt-7 rounded-md border border-line bg-white p-4">
            <p className="mb-3 flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              <Lock className="h-3 w-3" aria-hidden />
              Demo accounts
            </p>
            <ul className="space-y-1.5">
              {demoAccounts.map((account) => (
                <li key={account.email}>
                  <button
                    type="button"
                    onClick={() => {
                      setEmail(account.email)
                      setPassword(account.password)
                      setError('')
                    }}
                    className="flex w-full items-center justify-between gap-3 rounded px-2 py-1.5 text-left hover:bg-paper"
                  >
                    <span className="text-[13px] text-ink">{account.label}</span>
                    <span className="font-mono text-[11px] text-ink-500">{account.email}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
          ) : (
            <p className="mt-7 text-[12px] leading-relaxed text-ink-500">
              Forgotten your password? The exam cell administrator can issue a temporary one.
            </p>
          )}
        </div>
      </div>
    </div>
  )
}
