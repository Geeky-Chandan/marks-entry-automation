import { AlertTriangle, CheckCircle2, Info, Loader2, X, XCircle } from 'lucide-react'
import type { ReactNode } from 'react'

import { cn } from '../../lib/cn'
import { useUiStore } from '../../stores/uiStore'

export function Spinner({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-12 text-sm text-ink-500">
      <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
      {label}
    </div>
  )
}

export function EmptyState({
  title, message, action, icon,
}: { title: string; message: string; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center">
      {icon ? <div className="text-ink-300">{icon}</div> : null}
      <h3 className="text-[15px] font-semibold text-ink">{title}</h3>
      <p className="max-w-md text-[13px] leading-relaxed text-ink-500">{message}</p>
      {action}
    </div>
  )
}

export function Banner({
  tone = 'info', title, children, className,
}: { tone?: 'info' | 'warn' | 'bad' | 'ok'; title?: string; children: ReactNode; className?: string }) {
  const styles = {
    info: 'border-info/30 bg-info-bg text-info',
    warn: 'border-warn/30 bg-warn-bg text-warn',
    bad: 'border-bad/30 bg-bad-bg text-bad',
    ok: 'border-ok/30 bg-ok-bg text-ok',
  }
  const icons = {
    info: <Info className="h-4 w-4" />,
    warn: <AlertTriangle className="h-4 w-4" />,
    bad: <XCircle className="h-4 w-4" />,
    ok: <CheckCircle2 className="h-4 w-4" />,
  }
  return (
    <div className={cn('flex gap-3 rounded-md border px-4 py-3 text-[13px]', styles[tone], className)}>
      <span className="mt-0.5 shrink-0">{icons[tone]}</span>
      <div className="min-w-0 leading-relaxed">
        {title ? <p className="font-semibold">{title}</p> : null}
        <div className={title ? 'mt-0.5' : undefined}>{children}</div>
      </div>
    </div>
  )
}

export function ProgressBar({
  value, total, tone = 'seal', animated = false,
}: { value: number; total: number; tone?: 'seal' | 'brass'; animated?: boolean }) {
  const percent = total > 0 ? Math.min(100, Math.round((value / total) * 100)) : 0
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-line">
      <div
        role="progressbar"
        aria-valuenow={percent}
        aria-valuemin={0}
        aria-valuemax={100}
        className={cn(
          'h-full rounded-full transition-[width] duration-500',
          tone === 'seal' ? 'bg-seal' : 'bg-brass',
          animated && 'animate-bar-pulse',
        )}
        style={{ width: `${percent}%` }}
      />
    </div>
  )
}

export function Toaster() {
  const toasts = useUiStore((state) => state.toasts)
  const dismiss = useUiStore((state) => state.dismissToast)
  if (toasts.length === 0) return null

  const tones = {
    success: 'border-ok/30 bg-white text-ok',
    error: 'border-bad/30 bg-white text-bad',
    info: 'border-info/30 bg-white text-info',
  }

  return (
    <div className="no-print fixed bottom-5 right-5 z-[60] flex w-[min(420px,calc(100vw-2.5rem))] flex-col gap-2">
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role="status"
          className={cn(
            'flex animate-fade-up items-start gap-3 rounded-md border px-4 py-3 shadow-pop',
            tones[toast.tone],
          )}
        >
          <span className="mt-0.5 shrink-0">
            {toast.tone === 'success' ? <CheckCircle2 className="h-4 w-4" />
              : toast.tone === 'error' ? <XCircle className="h-4 w-4" />
                : <Info className="h-4 w-4" />}
          </span>
          <p className="min-w-0 flex-1 text-[13px] leading-relaxed text-ink">{toast.message}</p>
          <button
            type="button"
            aria-label="Dismiss"
            onClick={() => dismiss(toast.id)}
            className="shrink-0 rounded p-0.5 text-ink-300 hover:text-ink"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
    </div>
  )
}

export function StatTile({
  label, value, tone = 'neutral', hint,
}: { label: string; value: number | string; tone?: 'neutral' | 'ok' | 'warn' | 'bad' | 'info'; hint?: string }) {
  const tones = {
    neutral: 'border-line bg-white text-ink',
    ok: 'border-ok/25 bg-ok-bg text-ok',
    warn: 'border-warn/25 bg-warn-bg text-warn',
    bad: 'border-bad/25 bg-bad-bg text-bad',
    info: 'border-info/25 bg-info-bg text-info',
  }
  return (
    <div className={cn('rounded-lg border px-4 py-3', tones[tone])}>
      <p className="font-mono text-[11px] uppercase tracking-[0.14em] opacity-70">{label}</p>
      <p className="mt-1.5 text-2xl font-semibold tabular-nums">{value}</p>
      {hint ? <p className="mt-0.5 text-[12px] opacity-80">{hint}</p> : null}
    </div>
  )
}
