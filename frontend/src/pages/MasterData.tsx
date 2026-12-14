import { BookOpen, Building2, ClipboardList, GraduationCap, Users } from 'lucide-react'
import type { ComponentType } from 'react'
import { useSearchParams } from 'react-router-dom'

import { CoursesPanel } from '../components/admin/CoursesPanel'
import { ExamsPanel } from '../components/admin/ExamsPanel'
import { InstitutionPanel } from '../components/admin/InstitutionPanel'
import { StudentsPanel } from '../components/admin/StudentsPanel'
import { UsersPanel } from '../components/admin/UsersPanel'
import { AppShell } from '../components/layout/AppShell'
import { StatTile } from '../components/ui/Feedback'
import { useAdminOverview } from '../hooks/queries'
import { cn } from '../lib/cn'
import { useAuthStore } from '../stores/authStore'

type TabId = 'students' | 'courses' | 'exams' | 'staff' | 'institution'

interface TabDef {
  id: TabId
  label: string
  icon: ComponentType<{ className?: string }>
  adminOnly?: boolean
}

const TABS: TabDef[] = [
  { id: 'students', label: 'Students', icon: GraduationCap },
  { id: 'courses', label: 'Courses', icon: BookOpen },
  { id: 'exams', label: 'Exams', icon: ClipboardList },
  { id: 'staff', label: 'Staff accounts', icon: Users, adminOnly: true },
  { id: 'institution', label: 'Institution', icon: Building2, adminOnly: true },
]

export function MasterDataPage() {
  const role = useAuthStore((state) => state.user?.role)
  const isAdmin = role === 'admin'
  const canEdit = role === 'admin' || role === 'hod'
  const { data: overview } = useAdminOverview()
  const [params, setParams] = useSearchParams()

  const visible = TABS.filter((tab) => !tab.adminOnly || isAdmin)
  const requested = params.get('tab') as TabId | null
  const active: TabId = visible.some((tab) => tab.id === requested)
    ? (requested as TabId)
    : 'students'

  const selectTab = (id: TabId) => {
    const next = new URLSearchParams(params)
    next.set('tab', id)
    setParams(next, { replace: true })
  }

  return (
    <AppShell title="Master data" subtitle="Students, courses, exams, staff and institution">
      <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <StatTile label="Students" value={overview?.students ?? '—'}
          hint={overview?.inactive_students ? `${overview.inactive_students} inactive` : undefined} />
        <StatTile label="Courses" value={overview?.courses ?? '—'} />
        <StatTile label="Exams" value={overview?.exams ?? '—'} />
        <StatTile label="Enrollments" value={overview?.enrollments ?? '—'} />
        <StatTile label="Staff" value={overview?.users ?? '—'} />
        <StatTile label="Batches" value={overview?.batches ?? '—'} />
      </div>

      {!canEdit ? (
        <p className="mb-4 rounded-md border border-line bg-white px-4 py-2.5 text-[13px] text-ink-500">
          You can view master data. Changes are made by the Head of Department or the exam cell.
        </p>
      ) : null}

      <div className="mb-5 overflow-x-auto border-b border-line">
        <nav className="flex min-w-max gap-1" role="tablist">
          {visible.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active === id}
              onClick={() => selectTab(id)}
              className={cn(
                '-mb-px flex items-center gap-2 border-b-2 px-4 py-2.5 text-[13px] transition-colors',
                active === id
                  ? 'border-seal font-medium text-ink'
                  : 'border-transparent text-ink-500 hover:text-ink',
              )}
            >
              <Icon className="h-4 w-4" />
              {label}
            </button>
          ))}
        </nav>
      </div>

      {active === 'students' ? <StudentsPanel canEdit={canEdit} /> : null}
      {active === 'courses' ? <CoursesPanel canEdit={canEdit} /> : null}
      {active === 'exams' ? <ExamsPanel canEdit={canEdit} /> : null}
      {active === 'staff' && isAdmin ? <UsersPanel /> : null}
      {active === 'institution' && isAdmin ? <InstitutionPanel /> : null}
    </AppShell>
  )
}
