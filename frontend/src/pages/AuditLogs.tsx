import { ChevronDown, ChevronRight, Download, Search } from 'lucide-react'
import { useMemo, useState } from 'react'

import { auditExportUrl } from '../api/endpoints'
import type { AuditLog } from '../api/types'
import { AppShell } from '../components/layout/AppShell'
import { Button } from '../components/ui/Button'
import { Card, CardHeader } from '../components/ui/Card'
import { EmptyState, Spinner } from '../components/ui/Feedback'
import { Input, Label, Select } from '../components/ui/Field'
import { useAudit, useAuditActions } from '../hooks/queries'
import { formatDateTime, titleCase } from '../lib/format'

export function AuditLogsPage() {
  const [filters, setFilters] = useState<Record<string, string>>({
    search: '', action: '', entity_type: '', actor: '', date_from: '', date_to: '',
  })
  const [expanded, setExpanded] = useState<number | null>(null)

  const query = useMemo(
    () => Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== '')),
    [filters],
  )
  const { data: logs, isLoading } = useAudit(query)
  const { data: actions } = useAuditActions()

  const set = (key: string, value: string) =>
    setFilters((current) => ({ ...current, [key]: value }))

  return (
    <AppShell
      title="Audit logs"
      subtitle="Every action taken in this system, with the record before and after"
    >
      <Card className="mb-5">
        <CardHeader
          title="Filters"
          eyebrow="Narrow the trail"
          actions={
            <div className="flex gap-2">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setFilters({
                  search: '', action: '', entity_type: '', actor: '', date_from: '', date_to: '',
                })}
              >
                Clear
              </Button>
              <a href={auditExportUrl(query)} download>
                <Button size="sm" variant="secondary" icon={<Download className="h-3.5 w-3.5" />}>
                  Export CSV
                </Button>
              </a>
            </div>
          }
        />
        <div className="grid gap-4 px-5 py-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <Label htmlFor="audit-search">Search</Label>
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300" aria-hidden />
              <Input
                id="audit-search"
                className="pl-8"
                placeholder="Summary, action or actor"
                value={filters.search}
                onChange={(event) => set('search', event.target.value)}
              />
            </div>
          </div>
          <div>
            <Label htmlFor="audit-action">Action</Label>
            <Select
              id="audit-action"
              value={filters.action}
              onChange={(event) => set('action', event.target.value)}
            >
              <option value="">All actions</option>
              {(actions ?? []).map((action) => (
                <option key={action} value={action}>{titleCase(action)}</option>
              ))}
            </Select>
          </div>
          <div>
            <Label htmlFor="audit-entity">Entity</Label>
            <Select
              id="audit-entity"
              value={filters.entity_type}
              onChange={(event) => set('entity_type', event.target.value)}
            >
              <option value="">All entities</option>
              <option value="batch">Batch</option>
              <option value="batch_row">Record</option>
              <option value="automation_run">Automation run</option>
              <option value="user">User</option>
              <option value="settings">Settings</option>
            </Select>
          </div>
          <div>
            <Label htmlFor="audit-actor">Actor</Label>
            <Input
              id="audit-actor"
              placeholder="Name of the person"
              value={filters.actor}
              onChange={(event) => set('actor', event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="audit-from">From</Label>
            <Input
              id="audit-from"
              type="date"
              value={filters.date_from}
              onChange={(event) => set('date_from', event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="audit-to">To</Label>
            <Input
              id="audit-to"
              type="date"
              value={filters.date_to}
              onChange={(event) => set('date_to', event.target.value)}
            />
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="Trail" eyebrow={`${logs?.length ?? 0} entries`} />
        {isLoading ? <Spinner label="Loading audit trail" /> : null}
        {!isLoading && (logs?.length ?? 0) === 0 ? (
          <EmptyState
            title="No entries match these filters"
            message="Widen the date range or clear the filters to see the full trail."
          />
        ) : null}
        {!isLoading && logs && logs.length > 0 ? (
          <ul className="divide-y divide-line">
            {logs.map((log) => (
              <AuditRow
                key={log.id}
                log={log}
                open={expanded === log.id}
                onToggle={() => setExpanded(expanded === log.id ? null : log.id)}
              />
            ))}
          </ul>
        ) : null}
      </Card>
    </AppShell>
  )
}

function AuditRow({
  log, open, onToggle,
}: { log: AuditLog; open: boolean; onToggle: () => void }) {
  const hasDiff = Object.keys(log.before_state).length > 0
    || Object.keys(log.after_state).length > 0

  return (
    <li>
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-start gap-3 px-5 py-3 text-left hover:bg-paper/60"
      >
        <span className="mt-0.5 shrink-0 text-ink-300">
          {hasDiff
            ? (open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />)
            : <span className="block h-4 w-4" />}
        </span>
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-seal-light text-[10px] font-semibold text-seal">
          {log.actor_name.slice(0, 1).toUpperCase()}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-medium text-ink">{log.actor_name}</span>
            <span className="rounded border border-line bg-paper px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-ink-500">
              {log.action}
            </span>
            {log.entity_type ? (
              <span className="font-mono text-[11px] text-ink-300">
                {log.entity_type}#{log.entity_id}
              </span>
            ) : null}
          </span>
          <span className="mt-1 block text-[13px] leading-relaxed text-ink-500">
            {log.summary}
          </span>
        </span>
        <span className="shrink-0 font-mono text-[11px] text-ink-300">
          {formatDateTime(log.created_at)}
        </span>
      </button>

      {open && hasDiff ? (
        <div className="grid gap-3 border-t border-line bg-paper px-5 py-4 sm:grid-cols-2">
          <DiffPane title="Before" payload={log.before_state} />
          <DiffPane title="After" payload={log.after_state} />
        </div>
      ) : null}
    </li>
  )
}

function DiffPane({ title, payload }: { title: string; payload: Record<string, unknown> }) {
  return (
    <div>
      <p className="mb-1.5 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
        {title}
      </p>
      <pre className="max-h-64 overflow-auto rounded border border-line bg-white p-3 font-mono text-[11px] leading-relaxed text-ink">
        {Object.keys(payload).length === 0 ? '—' : JSON.stringify(payload, null, 2)}
      </pre>
    </div>
  )
}
