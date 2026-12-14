import {
  Bot, Database, LayoutDashboard, Network, ScrollText, Settings as SettingsIcon,
  Sparkles, Upload, X,
} from 'lucide-react'
import { NavLink } from 'react-router-dom'

import { cn } from '../../lib/cn'
import { useActiveProfile, useAiStatus, useBranding } from '../../hooks/queries'
import { useAuthStore } from '../../stores/authStore'
import { useUiStore } from '../../stores/uiStore'

const LINKS = [
  { to: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/automation', label: 'Automation', icon: Bot },
  { to: '/portal-profiles', label: 'Portal profiles', icon: Network },
  { to: '/upload', label: 'New marks entry', icon: Upload },
  { to: '/master-data', label: 'Master data', icon: Database },
  { to: '/audit', label: 'Audit logs', icon: ScrollText },
  { to: '/settings', label: 'Settings', icon: SettingsIcon },
]

export function Sidebar() {
  const { data: brand } = useBranding()
  const token = useAuthStore((state) => state.token)
  const { data: ai } = useAiStatus()
  const { data: profile, isError: profileError } = useActiveProfile(Boolean(token))
  const open = useUiStore((state) => state.sidebarOpen)
  const setSidebar = useUiStore((state) => state.setSidebar)

  return (
    <>
      {open ? (
        <button
          type="button"
          aria-label="Close navigation"
          onClick={() => setSidebar(false)}
          className="fixed inset-0 z-30 bg-ink/40 lg:hidden"
        />
      ) : null}

      <aside
        className={cn(
          'fixed inset-y-0 left-0 z-40 flex w-64 flex-col bg-ink text-white transition-transform lg:translate-x-0',
          open ? 'translate-x-0' : '-translate-x-full',
        )}
      >
        <div className="flex items-start gap-3 border-b border-white/10 px-5 py-5">
          <span className="mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-white p-1">
            <img src={brand?.logo_url ?? '/logo.png'} alt="" aria-hidden className="h-full w-full object-contain" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-[13px] font-semibold leading-snug">
              {brand?.short_name ?? 'Marks Entry'}
            </p>
            <p className="text-[11px] leading-snug text-ink-300">Marks Entry &amp; Verification</p>
          </div>
          <button
            type="button"
            aria-label="Close navigation"
            onClick={() => setSidebar(false)}
            className="rounded p-1 text-ink-300 hover:text-white lg:hidden"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <nav className="flex-1 space-y-1 px-3 py-4">
          {LINKS.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              onClick={() => setSidebar(false)}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-3 rounded-md px-3 py-2 text-[13px] transition-colors',
                  isActive
                    ? 'bg-white/10 font-medium text-white'
                    : 'text-ink-300 hover:bg-white/5 hover:text-white',
                )
              }
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden />
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="border-t border-white/10 px-5 py-4">
          {token ? (
            <p
              className="flex items-center gap-2 text-[11px] text-ink-300"
              title={profile ? `Active portal profile: ${profile.name}` : undefined}
            >
              <Network className="h-3.5 w-3.5 shrink-0" aria-hidden />
              <span className="truncate">
                {profile
                  ? `${profile.name} · v${profile.version}`
                  : profileError ? 'Portal profile unavailable' : 'Loading portal profile…'}
              </span>
            </p>
          ) : null}
          {token ? (
            <p
              className="mt-1 flex items-center gap-2 text-[11px] text-ink-300"
              title={ai?.available ? `Model: ${ai.model}` : ai?.reason}
            >
              <Sparkles className="h-3.5 w-3.5" aria-hidden />
              {ai?.available ? 'AI assistance on' : 'AI assistance off'}
            </p>
          ) : null}
          <p className="mt-1 font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300/70">
            Build 2.0.0
          </p>
        </div>
      </aside>
    </>
  )
}
