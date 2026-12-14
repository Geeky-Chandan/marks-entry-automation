import { LogOut, Menu } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { ROLE_LABELS } from '../../api/types'
import { AccountModal } from './AccountModal'

import { useAuthStore } from '../../stores/authStore'
import { useUiStore } from '../../stores/uiStore'
import { Button } from '../ui/Button'

interface TopbarProps {
  title: string
  subtitle?: string
}

export function Topbar({ title, subtitle }: TopbarProps) {
  const user = useAuthStore((state) => state.user)
  const signOut = useAuthStore((state) => state.signOut)
  const toggleSidebar = useUiStore((state) => state.toggleSidebar)
  const navigate = useNavigate()
  const [accountOpen, setAccountOpen] = useState(false)
  const mustChange = Boolean(user?.must_change_password)

  const initials = (user?.name ?? '')
    .split(' ')
    .filter((part) => /[A-Za-z]/.test(part))
    .slice(-2)
    .map((part) => part[0]?.toUpperCase())
    .join('')

  return (
    <header className="no-print sticky top-0 z-20 flex items-center gap-3 border-b border-line bg-paper/95 px-4 py-3 backdrop-blur sm:px-6">
      <button
        type="button"
        aria-label="Open navigation"
        onClick={toggleSidebar}
        className="rounded p-2 text-ink-500 hover:bg-line/60 lg:hidden"
      >
        <Menu className="h-5 w-5" />
      </button>

      <div className="min-w-0 flex-1">
        <h1 className="truncate text-[15px] font-semibold text-ink">{title}</h1>
        {subtitle ? (
          <p className="truncate text-[12px] text-ink-500">{subtitle}</p>
        ) : null}
      </div>

      <button
        type="button"
        onClick={() => setAccountOpen(true)}
        title="Account and password"
        className="hidden items-center gap-3 rounded-md px-2 py-1 hover:bg-line/50 sm:flex"
      >
        <div className="text-right">
          <p className="text-[13px] font-medium leading-tight text-ink">{user?.name}</p>
          <p className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-300">
            {ROLE_LABELS[user?.role ?? ''] ?? user?.role}
            {user?.employee_code ? ` · ${user.employee_code}` : ''}
          </p>
        </div>
        <div className="flex h-9 w-9 items-center justify-center rounded-full bg-seal text-[13px] font-semibold text-white">
          {initials || 'U'}
        </div>
      </button>

      <AccountModal
        open={accountOpen || mustChange}
        forced={mustChange}
        onClose={() => setAccountOpen(false)}
      />

      <Button
        size="sm"
        variant="ghost"
        icon={<LogOut className="h-4 w-4" />}
        onClick={() => {
          signOut()
          navigate('/login')
        }}
      >
        <span className="hidden sm:inline">Sign out</span>
      </Button>
    </header>
  )
}
