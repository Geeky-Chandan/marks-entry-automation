import {
  ArrowRight, Bot, CalendarClock, ClipboardCheck, ExternalLink, FileSpreadsheet, FileStack,
  KeyRound, ListOrdered, MapPin, MousePointerClick, PackageOpen, PauseCircle, RefreshCcw,
  Radio, ScanSearch, ShieldCheck, Sparkles, WifiOff, Wrench,
} from 'lucide-react'
import type { ComponentType } from 'react'
import { Link } from 'react-router-dom'

import { Button } from '../components/ui/Button'
import { useBranding } from '../hooks/queries'

/**
 * An illustrative engine event log in the format the run page shows (action
 * names from docs/PORTAL_PROFILE_SPEC.md section 4). It is static copy, not
 * live data, and is labelled as an example on the page.
 */
const RUN_LOG = [
  { action: 'portal.login', detail: 'Signed in to the examination portal', time: '0.9 s', tone: 'info' },
  { action: 'portal.page', detail: 'Page 1 of 3', time: '', tone: 'info' },
  { action: 'row.fill', detail: '01419051724 → 34', time: '0.2 s', tone: 'ok' },
  { action: 'locator.healed', detail: 'marks_input matched fallback candidate 3 (xpath)', time: '', tone: 'heal' },
  { action: 'portal.transient_error', detail: 'HTTP 503, backing off before retrying', time: '', tone: 'warn' },
  { action: 'row.retry', detail: 'Attempt 2 of 3 succeeded', time: '0.6 s', tone: 'warn' },
  { action: 'portal.relogin', detail: 'Session expired, signed in again, same record', time: '1.1 s', tone: 'warn' },
  { action: 'portal.preview', detail: 'Confirmation page reached, all 3 pages', time: '0.8 s', tone: 'info' },
  { action: 'run.dry_stop', detail: 'Stopped before Final Submit', time: '', tone: 'ok' },
] as const

const TONE_CLASS: Record<string, string> = {
  ok: 'text-ok',
  warn: 'text-warn',
  info: 'text-info',
  heal: 'text-info',
}

interface Feature {
  icon: ComponentType<{ className?: string }>
  title: string
  body: string
}

const ENGINE: Feature[] = [
  {
    icon: Bot,
    title: 'Driven by a portal profile',
    body: 'Paths and an ordered list of locator candidates per element live in a versioned JSON profile, not in code. A new portal is a new profile.',
  },
  {
    icon: Wrench,
    title: 'Self-healing locators',
    body: 'CSS, XPath, visible text, label or placeholder. When the first candidate breaks, the next one is used, and every heal is logged and counted.',
  },
  {
    icon: RefreshCcw,
    title: 'Retries with backoff',
    body: 'Transient portal errors are retried with exponential backoff and jitter. A circuit breaker stops a run that keeps failing instead of failing every record.',
  },
  {
    icon: KeyRound,
    title: 'Session recovery',
    body: 'An expired portal session is detected, the engine signs in again and carries on from the same record.',
  },
  {
    icon: FileStack,
    title: 'Pagination',
    body: 'Multi-page mark sheets are walked page by page with Save & Next until the confirmation page.',
  },
  {
    icon: ListOrdered,
    title: 'Job queue and workers',
    body: 'Runs queue with a priority and an optional start time. A worker pool claims them; runs left behind by a crash are marked interrupted and resume from their checkpoint.',
  },
  {
    icon: PackageOpen,
    title: 'Trace replay',
    body: 'Each run can save a Playwright trace and video, so any step can be replayed action by action with its DOM snapshot.',
  },
  {
    icon: ScanSearch,
    title: 'Read-back reconciliation',
    body: 'After a live submit the portal records page is read back and every stored mark is compared with the approved sheet.',
  },
]

const EXTENSION: Feature[] = [
  {
    icon: MousePointerClick,
    title: 'Fills the tab you are signed in to',
    body: 'Approved marks are typed into the portal page the faculty member already has open, using the same profile as the engine.',
  },
  {
    icon: ShieldCheck,
    title: 'Never clicks Final Submit',
    body: 'The extension stops at the portal\'s own confirmation step. The person submits and records the acknowledgement reference.',
  },
  {
    icon: Sparkles,
    title: 'Recorder teaches the engine',
    body: 'On an unfamiliar portal, the recorder watches someone click through it and uploads a draft profile. An admin reviews, tests and activates it.',
  },
  {
    icon: WifiOff,
    title: 'Offline-safe event queue',
    body: 'Progress events are queued in the browser and replayed when the connection returns. Each carries an id, so a replay never duplicates the log.',
  },
  {
    icon: PauseCircle,
    title: 'Pauses instead of guessing',
    body: 'If the portal session expires mid-sheet, the run pauses until the person signs in again, then continues.',
  },
  {
    icon: Radio,
    title: 'Watched live from the web app',
    body: 'Every fill, skip and failure reaches the run page as it happens, and extension runs sit beside engine runs in the automation console.',
  },
]

const PIPELINE: Feature[] = [
  {
    icon: FileSpreadsheet,
    title: 'Reads the sheet as it is',
    body: 'Letterheads above the header, columns called “En. No”, marks written as “AB”: handled. Photos and scans of paper sheets are read on the server, offline.',
  },
  {
    icon: ClipboardCheck,
    title: 'Catches what a person misses',
    body: 'Blanks, marks over the maximum, duplicates and statistical outliers are flagged before anything moves.',
  },
  {
    icon: ShieldCheck,
    title: 'Nothing without approval',
    body: 'Every row is bound to a roster student, reviewed, and locked behind a typed confirmation.',
  },
  {
    icon: CalendarClock,
    title: 'Dry run first',
    body: 'The whole sequence runs up to the confirmation page without submitting before the live run is unlocked.',
  },
]

function FeatureGrid({
  items, dark = false, columns = 4,
}: { items: Feature[]; dark?: boolean; columns?: 3 | 4 }) {
  return (
    <div className={`grid gap-8 sm:grid-cols-2 ${columns === 3 ? 'lg:grid-cols-3' : 'lg:grid-cols-4'}`}>
      {items.map(({ icon: Icon, title, body }) => (
        <div key={title}>
          <Icon className={dark ? 'h-5 w-5 text-gold' : 'h-5 w-5 text-seal'} aria-hidden />
          <h3 className={`mt-3 text-[14px] font-semibold ${dark ? 'text-white' : 'text-ink'}`}>{title}</h3>
          <p className={`mt-1.5 text-[13px] leading-relaxed ${dark ? 'text-ink-300' : 'text-ink-500'}`}>{body}</p>
        </div>
      ))}
    </div>
  )
}

function SectionHeading({ eyebrow, title, body, dark = false }: {
  eyebrow: string; title: string; body: string; dark?: boolean
}) {
  return (
    <div className="mb-8 max-w-2xl">
      <p className={`font-mono text-[11px] uppercase tracking-[0.16em] ${dark ? 'text-gold' : 'text-ink-300'}`}>
        {eyebrow}
      </p>
      <h2 className={`mt-2 font-serif text-[1.75rem] font-bold leading-tight tracking-tight ${dark ? 'text-white' : 'text-ink'}`}>
        {title}
      </h2>
      <p className={`mt-3 text-[14px] leading-relaxed ${dark ? 'text-ink-300' : 'text-ink-500'}`}>{body}</p>
    </div>
  )
}

export function LandingPage() {
  const { data: brand } = useBranding()

  const university = brand?.name ?? ''
  const campus = brand?.campus ?? ''
  const year = brand?.academic_year ?? ''

  return (
    <div className="min-h-screen bg-paper">
      {/* ── Masthead ─────────────────────────────────────────────── */}
      <header className="bg-ink text-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-4 px-5 py-4">
          <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-white p-1">
            <img src={brand?.logo_url ?? '/logo.png'} alt="" aria-hidden className="h-full w-full object-contain" />
          </span>

          <div className="min-w-0 flex-1">
            <p className="font-serif text-[16px] font-semibold leading-tight tracking-tight sm:hidden">
              {brand?.short_name ?? ''}
            </p>
            <p className="hidden font-serif text-[17px] font-semibold leading-tight tracking-tight sm:block">
              {university}
            </p>
            <p className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.16em] text-ink-300 sm:text-[11px]">
              Examination Division
              <span className="hidden sm:inline"> · East Delhi Campus</span>
            </p>
          </div>

          <Link to="/login" className="shrink-0">
            <Button variant="primary" icon={<ArrowRight className="h-4 w-4" />}>
              Faculty login
            </Button>
          </Link>
        </div>
        <div aria-hidden className="h-1 bg-gold" />
      </header>

      {/* ── Notice strip ─────────────────────────────────────────── */}
      <div className="border-b border-line bg-gold-light">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-5 py-2">
          <p className="font-mono text-[11px] uppercase tracking-[0.14em] text-gold-dark">
            Internal Assessment · Academic Year {year}
          </p>
          <p className="font-mono text-[11px] text-gold-dark">
            Marks Entry &amp; Verification Utility
          </p>
        </div>
      </div>

      {/* ── Hero ─────────────────────────────────────────────────── */}
      <section className="mx-auto max-w-6xl px-5 py-14">
        <div className="grid items-start gap-10 lg:grid-cols-[1fr_1.05fr]">
          <div>
            <h1 className="font-serif text-[2.4rem] font-bold leading-[1.1] tracking-tight text-ink sm:text-[3rem]">
              The portal has no API.
              <br />
              <span className="text-seal">So a browser enters the marks.</span>
            </h1>

            <p className="mt-6 max-w-xl text-[15px] leading-relaxed text-ink-500">
              Internal assessment marks are retyped one student at a time into an
              examination portal. Here, once a sheet is verified and approved, a
              Playwright engine signs in and enters every mark itself: driven by a
              portal profile, healing broken locators, retrying transient errors,
              recovering expired sessions and walking paginated sheets. Faculty who
              prefer their own browser use the Chrome extension, which fills the
              open portal tab and leaves Final Submit to them.
            </p>

            <div className="mt-8 flex flex-wrap gap-3">
              <Link to="/login">
                <Button variant="primary" size="lg" icon={<ArrowRight className="h-4 w-4" />}>
                  Faculty login
                </Button>
              </Link>
            </div>

            <p className="mt-6 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              Authorised faculty only · Every action is recorded
            </p>
          </div>

          {/* Signature element: an engine event log, the artifact every run produces. */}
          <div>
            <figure className="overflow-hidden rounded-lg border border-line bg-white shadow-card">
              <div aria-hidden className="h-1.5 bg-gold" />

              <figcaption className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line px-4 py-3">
                <span className="font-mono text-[10px] uppercase tracking-[0.16em] text-ink-300">
                  Example · dry run · engine event log
                </span>
                <span className="rounded border border-line bg-paper px-2 py-0.5 font-mono text-[10px] text-ink-500">
                  profile v3
                </span>
              </figcaption>

              <table className="w-full text-[12px]">
                <caption className="sr-only">Illustrative event log of an automation dry run</caption>
                <tbody>
                  {RUN_LOG.map((entry, index) => (
                    <tr
                      key={`${entry.action}-${index}`}
                      className={`animate-row-in border-b border-line last:border-0 ${entry.tone === 'heal' ? 'bg-info-bg/60' : ''}`}
                      style={{ animationDelay: `${index * 70}ms` }}
                    >
                      <td className={`whitespace-nowrap px-4 py-2 font-mono text-[11px] ${TONE_CLASS[entry.tone]}`}>
                        {entry.action}
                      </td>
                      <td className="px-2 py-2 text-ink">{entry.detail}</td>
                      <td className="whitespace-nowrap px-4 py-2 text-right font-mono tabular-nums text-ink-300">
                        {entry.time}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-paper px-4 py-3">
                <span className="stamp text-[11px]">Dry run</span>
                <p className="text-right text-[12px] leading-snug text-ink-500">
                  3 pages · 1 heal · 1 retry · 1 re-login
                  <br />
                  <span className="font-mono text-[11px]">Live run unlocked after a clean dry run</span>
                </p>
              </div>
            </figure>

            <p className="mt-3 text-[12px] leading-relaxed text-ink-300">
              An illustrative log in the format the engine writes. Signed-in staff watch real
              runs live, step by step.
            </p>
          </div>
        </div>
      </section>

      {/* ── Automation engine ────────────────────────────────────── */}
      <section className="border-y border-line bg-white">
        <div className="mx-auto max-w-6xl px-5 py-14">
          <SectionHeading
            eyebrow="Automation engine"
            title="Built for portals that change and fail."
            body="Server-side Playwright workers that take runs from a queue. Every action is timed and logged; heals, retries and re-logins are counted per run and shown in the automation console."
          />
          <FeatureGrid items={ENGINE} />
        </div>
      </section>

      {/* ── Chrome extension ─────────────────────────────────────── */}
      <section className="bg-ink">
        <div className="mx-auto max-w-6xl px-5 py-14">
          <SectionHeading
            dark
            eyebrow="Chrome extension · Manifest V3"
            title="The same portal profile, in the faculty member's own browser."
            body="For faculty who would rather drive the portal signed in as themselves. The extension uses the active portal profile and reports every step back to the same run log the engine writes."
          />
          <FeatureGrid items={EXTENSION} dark columns={3} />
        </div>
      </section>

      {/* ── Verification pipeline ────────────────────────────────── */}
      <section className="border-b border-line bg-white">
        <div className="mx-auto max-w-6xl px-5 py-12">
          <SectionHeading
            eyebrow="Before the browser moves"
            title="Only verified, approved marks reach the portal."
            body="The automation is the last step of a pipeline that checks the sheet first."
          />
          <FeatureGrid items={PIPELINE} />
        </div>
      </section>

      {/* ── Footer ───────────────────────────────────────────────── */}
      <footer className="bg-ink text-white">
        <div aria-hidden className="h-1 bg-gold" />
        <div className="mx-auto grid max-w-6xl gap-8 px-5 py-10 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <p className="font-serif text-[15px] font-semibold leading-tight">
              {university}
            </p>
            <p className="mt-2 flex items-start gap-2 text-[13px] leading-relaxed text-ink-300">
              <MapPin className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
              {campus}
            </p>
          </div>

          {brand?.website ? (
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-gold">
                Reference
              </p>
              <a
                href={brand.website}
                target="_blank"
                rel="noreferrer"
                className="mt-3 inline-flex items-center gap-1.5 text-[13px] text-ink-300 underline-offset-4 hover:text-white hover:underline"
              >
                Institution website
                <ExternalLink className="h-3 w-3" aria-hidden />
              </a>
            </div>
          ) : null}
        </div>

        <div className="border-t border-white/10">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-2 px-5 py-4">
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">
              Playwright · Chrome MV3 · FastAPI · Server-Sent Events · React · TypeScript · SQLAlchemy · Claude
            </p>
            <p className="font-mono text-[10px] text-ink-300">
              Built for Smart India Hackathon 2026
            </p>
          </div>
        </div>
      </footer>
    </div>
  )
}
