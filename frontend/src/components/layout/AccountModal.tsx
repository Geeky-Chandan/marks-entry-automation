import { KeyRound } from 'lucide-react'
import { useState } from 'react'

import { errorMessage } from '../../api/client'
import { changePassword, updateProfile } from '../../api/endpoints'
import { ROLE_LABELS } from '../../api/types'
import { useToast } from '../../hooks/queries'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../ui/Button'
import { Banner } from '../ui/Feedback'
import { FieldError, Input, Label } from '../ui/Field'
import { Modal } from '../ui/Modal'

interface AccountModalProps {
  open: boolean
  onClose: () => void
  /** Set when the account still has an admin-issued temporary password. */
  forced?: boolean
}

export function AccountModal({ open, onClose, forced = false }: AccountModalProps) {
  const user = useAuthStore((state) => state.user)
  const signIn = useAuthStore((state) => state.signIn)
  const toast = useToast()

  const [name, setName] = useState(user?.name ?? '')
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const savePassword = async () => {
    setError('')
    if (next.length < 8) return setError('Use at least 8 characters.')
    if (next !== confirm) return setError('The two new passwords do not match.')
    setBusy(true)
    try {
      const result = await changePassword(current, next)
      signIn(result.token, result.user)
      toast('success', 'Password changed. Other sessions have been signed out.')
      setCurrent('')
      setNext('')
      setConfirm('')
      onClose()
    } catch (caught) {
      setError(errorMessage(caught, 'Could not change the password.'))
    } finally {
      setBusy(false)
    }
  }

  const saveName = async () => {
    try {
      const updated = await updateProfile(name)
      const token = useAuthStore.getState().token
      if (token) signIn(token, updated)
      toast('success', 'Profile updated.')
    } catch (caught) {
      toast('error', errorMessage(caught))
    }
  }

  return (
    <Modal
      open={open}
      onClose={forced ? () => undefined : onClose}
      title={forced ? 'Choose a new password' : 'Your account'}
      description={
        forced
          ? 'You signed in with a temporary password issued by the exam cell. Replace it to continue.'
          : `${user?.email ?? ''} · ${ROLE_LABELS[user?.role ?? ''] ?? user?.role ?? ''}`
      }
      width="md"
    >
      <div className="space-y-5">
        {!forced ? (
          <div>
            <Label htmlFor="acct-name">Display name</Label>
            <div className="flex gap-2">
              <Input id="acct-name" value={name} onChange={(e) => setName(e.target.value)} />
              <Button
                variant="secondary"
                onClick={() => void saveName()}
                disabled={!name.trim() || name === user?.name}
              >
                Save
              </Button>
            </div>
          </div>
        ) : (
          <Banner tone="warn">Temporary passwords must be replaced at first sign-in.</Banner>
        )}

        <div className="space-y-3">
          <p className="flex items-center gap-2 text-[13px] font-medium text-ink">
            <KeyRound className="h-4 w-4" aria-hidden /> Change password
          </p>
          <div>
            <Label htmlFor="acct-current">Current password</Label>
            <Input
              id="acct-current"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="acct-new" hint="at least 8 characters, letters and digits">
              New password
            </Label>
            <Input
              id="acct-new"
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(e) => setNext(e.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="acct-confirm">Repeat new password</Label>
            <Input
              id="acct-confirm"
              type="password"
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void savePassword() }}
            />
          </div>
          <FieldError>{error}</FieldError>
          <Button
            variant="primary"
            loading={busy}
            disabled={!current || !next || !confirm}
            onClick={() => void savePassword()}
          >
            Change password
          </Button>
        </div>
      </div>
    </Modal>
  )
}
