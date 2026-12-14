import { Check, Copy, KeyRound, Pencil, Plus } from 'lucide-react'
import { useState } from 'react'
import type { ReactNode } from 'react'

import * as api from '../../api/endpoints'
import { ROLE_LABELS } from '../../api/types'
import type { User } from '../../api/types'
import { useAdminMutation, useUsers } from '../../hooks/queries'
import { formatRelative } from '../../lib/format'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../ui/Button'
import { Card, CardHeader } from '../ui/Card'
import { Banner, EmptyState, Spinner } from '../ui/Feedback'
import { FieldError, Input, Label, Select, Toggle } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pill } from '../ui/StatusPill'

function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

const ROLE_TONE: Record<string, 'seal' | 'info' | 'neutral'> = {
  admin: 'seal', hod: 'info', faculty: 'neutral',
}

export function UsersPanel() {
  const me = useAuthStore((state) => state.user)
  const { data: users, isLoading } = useUsers()
  const [editing, setEditing] = useState<User | null>(null)
  const [creating, setCreating] = useState(false)
  const [resetting, setResetting] = useState<User | null>(null)
  const [secret, setSecret] = useState<{ email: string; password: string } | null>(null)

  const reset = useAdminMutation(
    (user: User) => api.resetUserPassword(user.id),
    'Password reset. Their other sessions were signed out.',
  )

  return (
    <>
      <Card>
        <CardHeader
          title="Staff accounts"
          eyebrow={`${users?.length ?? 0} accounts`}
          description="Faculty upload and review marks. Heads of department also manage courses, exams and students. Exam cell admins manage accounts, settings and the institution."
          actions={(
            <Button size="sm" variant="primary" icon={<Plus className="h-4 w-4" />}
              onClick={() => setCreating(true)}>
              Add account
            </Button>
          )}
        />
        {isLoading ? <Spinner label="Loading accounts" /> : null}
        {!isLoading && (users?.length ?? 0) === 0 ? (
          <EmptyState title="No accounts" message="Create the first faculty account." />
        ) : null}
        {users && users.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-max text-[13px]">
              <thead>
                <tr className="border-b border-line bg-paper text-left">
                  <Th>Name</Th>
                  <Th>Email</Th>
                  <Th>Role</Th>
                  <Th>Department</Th>
                  <Th>Employee code</Th>
                  <Th>Last sign-in</Th>
                  <Th>Status</Th>
                  <Th className="text-right">Actions</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {users.map((user) => (
                  <tr key={user.id} className="hover:bg-paper/60">
                    <td className="px-4 py-2.5 text-ink">
                      {user.name}
                      {user.id === me?.id ? <span className="ml-1.5 text-[11px] text-ink-300">(you)</span> : null}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-[12px] text-ink-500">{user.email}</td>
                    <td className="px-4 py-2.5">
                      <Pill tone={ROLE_TONE[user.role] ?? 'neutral'}>{ROLE_LABELS[user.role] ?? user.role}</Pill>
                    </td>
                    <td className="max-w-[16rem] truncate px-4 py-2.5 text-ink-500">{user.department || '—'}</td>
                    <td className="px-4 py-2.5 font-mono text-[12px] text-ink-500">{user.employee_code || '—'}</td>
                    <td className="px-4 py-2.5 text-ink-500">
                      {user.last_login_at ? formatRelative(user.last_login_at) : 'Never'}
                      {user.must_change_password ? (
                        <span className="block text-[11px] text-warn">Must change password</span>
                      ) : null}
                    </td>
                    <td className="px-4 py-2.5">
                      <Pill tone={user.is_active ? 'ok' : 'neutral'}>{user.is_active ? 'Active' : 'Deactivated'}</Pill>
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex justify-end gap-1">
                        <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />}
                          onClick={() => setEditing(user)}>Edit</Button>
                        <Button size="sm" variant="ghost" icon={<KeyRound className="h-3.5 w-3.5" />}
                          onClick={() => setResetting(user)}>Reset password</Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>

      {creating || editing ? (
        <UserModal
          user={editing}
          isSelf={editing?.id === me?.id}
          onClose={() => { setCreating(false); setEditing(null) }}
          onCreated={(email, password) => setSecret({ email, password })}
        />
      ) : null}

      <Modal
        open={resetting !== null}
        width="md"
        title="Reset password"
        onClose={() => setResetting(null)}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setResetting(null)}>Cancel</Button>
            <Button variant="danger" loading={reset.isPending}
              onClick={() => resetting && reset.mutate(resetting, {
                onSuccess: (result) => {
                  setSecret({ email: resetting.email, password: result.temporary_password })
                  setResetting(null)
                },
              })}>
              Reset password
            </Button>
          </>
        )}
      >
        <p className="text-[13px] leading-relaxed text-ink-500">
          Generate a new temporary password for <span className="font-medium text-ink">{resetting?.name}</span>?
          Their current password stops working and every open session is signed out.
        </p>
      </Modal>

      <TemporaryPasswordModal secret={secret} onClose={() => setSecret(null)} />
    </>
  )
}

function UserModal({
  user, isSelf, onClose, onCreated,
}: {
  user: User | null
  isSelf: boolean
  onClose: () => void
  onCreated: (email: string, password: string) => void
}) {
  const [name, setName] = useState(user?.name ?? '')
  const [email, setEmail] = useState(user?.email ?? '')
  const [role, setRole] = useState(user?.role ?? 'faculty')
  const [department, setDepartment] = useState(user?.department ?? '')
  const [employeeCode, setEmployeeCode] = useState(user?.employee_code ?? '')
  const [password, setPassword] = useState('')
  const [active, setActive] = useState(user?.is_active ?? true)
  const [error, setError] = useState('')

  const create = useAdminMutation(api.createUser, (r) => `Created an account for ${r.user.name}.`)
  const update = useAdminMutation(
    (patch: Parameters<typeof api.updateUser>[1]) => api.updateUser(user?.id as number, patch),
    (u) => `Saved ${u.name}.`,
  )

  const submit = () => {
    if (!name.trim()) {
      setError("Enter the person's name.")
      return
    }
    if (!user && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) {
      setError('Enter a valid email address.')
      return
    }
    if (!user && password && password.length < 8) {
      setError('A chosen password needs at least 8 characters. Leave it blank to generate one.')
      return
    }
    setError('')
    if (user) {
      update.mutate({
        name: name.trim(), role, department: department.trim(),
        employee_code: employeeCode.trim(), is_active: active,
      }, { onSuccess: onClose })
    } else {
      create.mutate({
        name: name.trim(), email: email.trim(), role, department: department.trim(),
        employee_code: employeeCode.trim(), password: password || undefined,
      }, {
        onSuccess: (result) => {
          onClose()
          onCreated(result.user.email, result.temporary_password)
        },
      })
    }
  }

  return (
    <Modal
      open
      title={user ? `Edit ${user.name}` : 'Add staff account'}
      onClose={onClose}
      footer={(
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={create.isPending || update.isPending} onClick={submit}>
            {user ? 'Save changes' : 'Create account'}
          </Button>
        </>
      )}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="us-name">Full name</Label>
          <Input id="us-name" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="us-email">Email</Label>
          <Input id="us-email" type="email" disabled={Boolean(user)} value={email}
            onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="us-role">Role</Label>
          <Select id="us-role" value={role} disabled={isSelf} onChange={(e) => setRole(e.target.value)}>
            {Object.entries(ROLE_LABELS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </Select>
          {isSelf ? <p className="mt-1 text-[12px] text-ink-500">You cannot change your own role.</p> : null}
        </div>
        <div>
          <Label htmlFor="us-code">Employee code</Label>
          <Input id="us-code" className="font-mono" value={employeeCode}
            onChange={(e) => setEmployeeCode(e.target.value)} />
        </div>
        <div className="sm:col-span-2">
          <Label htmlFor="us-dept" hint="blank uses the institution's department">Department</Label>
          <Input id="us-dept" value={department} onChange={(e) => setDepartment(e.target.value)} />
        </div>
        {!user ? (
          <div className="sm:col-span-2">
            <Label htmlFor="us-pass" hint="optional">Initial password</Label>
            <Input id="us-pass" type="text" className="font-mono" autoComplete="new-password"
              placeholder="Leave blank to generate a strong one" value={password}
              onChange={(e) => setPassword(e.target.value)} />
          </div>
        ) : (
          <div className="sm:col-span-2">
            <Toggle
              checked={active}
              onChange={(next) => { if (!isSelf) setActive(next) }}
              label="Account active"
              description={isSelf
                ? 'You cannot deactivate your own account.'
                : 'Deactivating signs the person out everywhere and blocks sign-in. Their history stays in the audit log.'}
            />
          </div>
        )}
      </div>
      <FieldError>{error}</FieldError>
    </Modal>
  )
}

function TemporaryPasswordModal({
  secret, onClose,
}: { secret: { email: string; password: string } | null; onClose: () => void }) {
  const [copied, setCopied] = useState(false)

  const copy = async () => {
    if (!secret) return
    try {
      await navigator.clipboard.writeText(secret.password)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  return (
    <Modal
      open={secret !== null}
      width="md"
      title="Temporary password"
      description="Shown once. Share it with the person through a private channel."
      onClose={() => { setCopied(false); onClose() }}
      footer={<Button variant="primary" onClick={() => { setCopied(false); onClose() }}>Done</Button>}
    >
      <p className="mb-2 text-[13px] text-ink-500">
        Account: <span className="font-mono text-ink">{secret?.email}</span>
      </p>
      <div className="flex items-center gap-2">
        <code className="flex-1 rounded-md border border-line bg-paper px-3 py-2.5 font-mono text-[15px] tracking-wide text-ink">
          {secret?.password}
        </code>
        <Button variant="secondary"
          icon={copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
          onClick={() => void copy()}>
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <Banner tone="info" className="mt-4">
        They will be asked to choose their own password the first time they sign in. This
        password cannot be shown again; reset it if it is lost.
      </Banner>
    </Modal>
  )
}
