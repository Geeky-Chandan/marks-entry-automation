# Security & Privacy Guidelines

**AI-Assisted Automated Internal Examination Marks Entry & Verification System**
GGSIPU EDC · Smart India Hackathon 2026

This document states what the system does with student data, what protections
exist today, and — plainly — what does not yet meet production standard. It is
written for an examination cell that would have to sign off on deploying it.

---

## Contents

1. [What data the system handles](#1-what-data-the-system-handles)
2. [Where data lives](#2-where-data-lives)
3. [Data minimisation](#3-data-minimisation)
4. [Access control](#4-access-control)
5. [Authentication](#5-authentication)
6. [Credential handling](#6-credential-handling)
7. [The approval gate](#7-the-approval-gate)
8. [Audit trail](#8-audit-trail)
9. [Screenshots and artifacts](#9-screenshots-and-artifacts)
10. [Chrome extension](#10-chrome-extension)
11. [Input validation and injection](#11-input-validation-and-injection)
12. [Error handling](#12-error-handling)
13. [Known gaps before production](#13-known-gaps-before-production)
14. [Deployment checklist](#14-deployment-checklist)
15. [Data retention and deletion](#15-data-retention-and-deletion)
16. [Incident response](#16-incident-response)

---

## 1. What data the system handles

| Category | Fields | Sensitivity |
|---|---|---|
| **Student identity** | Enrollment number, full name, semester, section | Personal data |
| **Academic** | Internal assessment marks, absence status | Sensitive academic record |
| **Faculty identity** | Name, institutional email, role, employee code | Personal data |
| **Provenance** | Uploaded filename, SHA-256 hash, upload timestamp | Operational |
| **Behavioural** | Every action taken, by whom, when, with before/after state | Operational |
| **Portal credentials** | Examination portal username and password | **Highly sensitive** |

The system holds **no** contact details, addresses, dates of birth, photographs,
government identifiers, biometrics, financial data, or any category beyond what
is strictly needed to place a mark against a student.

---

## 2. Where data lives

Everything is local. Nothing is transmitted to any third party.

| Store | Contents | Location |
|---|---|---|
| `backend/marks.db` | Roster, batches, rows, runs, audit logs, settings | Institution's machine |
| `mock-portal/portal.db` | Marks recorded on the demo portal | Institution's machine |
| `backend/artifacts/uploads/` | Original uploaded files, verbatim | Institution's machine |
| `backend/artifacts/screenshots/` | Portal screenshots per record | Institution's machine |
| Browser `localStorage` | Session token and the signed-in user's name and role | Faculty member's browser |
| Extension `chrome.storage.local` | Session token, API address | Faculty member's browser |

**No external API is called. No analytics. No telemetry. No cloud storage.** The
only network traffic leaving the machine is to the examination portal itself,
which is the institution's own system.

---

## 3. Data minimisation

- The extension receives **only** the rows of the batch it is about to fill —
  enrollment number, name and mark. It never receives the full roster, other
  batches, or any audit history.
- `GET /api/extension/batches` returns approved batches only. Draft and
  in-progress work is never exposed to the extension.
- `GET /api/branding` is deliberately public because the login screen needs the
  institution name before anyone has a token. It returns institution details
  only — never student or faculty data.
- The portal password is returned from `GET /api/settings` as `********`, never
  in plaintext, even to an authenticated administrator.

---

## 4. Access control

| Resource | Requirement |
|---|---|
| Every `/api/*` route | Valid bearer token |
| Exceptions | `/api/health`, `/api/branding` — neither returns personal data |
| Run screenshots | Valid bearer token; verified fixed during development |
| CSV exports | Valid bearer token |
| Extension endpoints | Valid bearer token **and** an approved batch |

Three roles exist — `faculty`, `hod`, `admin` — and are recorded on every audit
entry. **Role-based route restriction is not yet enforced**: any signed-in user
can currently read any batch and the full audit log. See
[section 13](#13-known-gaps-before-production).

---

## 5. Authentication

- Tokens are HMAC-SHA256 signed with a server-side secret and carry a 12-hour
  expiry. A tampered or expired token is rejected.
- Tokens are stateless — the server holds no session table — so there is no
  session store to leak.
- The frontend clears the token and redirects to the login screen on any `401`.
- The extension clears its stored token on `401`, so a revoked account cannot
  keep filling marks.

---

## 6. Credential handling

**Faculty credentials.** Passwords are stored hashed, never in plaintext. The
current hash is salted SHA-256 — adequate for a local demo, **not adequate for
production**. See [section 13](#13-known-gaps-before-production).

**Portal credentials.** Two delivery paths handle this differently, and the
difference matters:

| Path | Where the portal credential lives |
|---|---|
| Server-side Playwright | Stored in the `app_settings` table on the institution's server |
| **Chrome extension** | **Nowhere on our server.** The extension works inside the faculty member's existing portal session |

The extension path exists precisely for institutions unwilling to hand over
portal credentials to any system. It is the more privacy-preserving option and
should be preferred where the choice exists.

**Extension token isolation.** Only the background service worker holds the API
token. The popup and the content script never see a credential. The content
script runs inside the portal page and could in principle be observed by that
page; it is given no secret to observe.

---

## 7. The approval gate

The strongest control in the system is structural rather than cryptographic.

A batch moves through a state machine. Every state-changing endpoint asserts the
current state and returns `409 Conflict` on an illegal transition:

```
UPLOADED → VALIDATED → MATCHED → APPROVED → DRY_RUN_PASSED → SUBMITTING → COMPLETED
```

Consequences that hold by construction, not by convention:

- Marks cannot reach the portal unless a person typed `APPROVE`.
- After approval, records are locked — editing a row returns `409`.
- The live run is blocked until a dry run passes cleanly (configurable; the
  change is itself audited).
- Double submission is impossible — a second run on a completed batch is
  refused.
- The Chrome extension refuses unapproved batches, and the server engine refuses
  to take over an extension run.

**No automated path exists from an uploaded file to a submitted mark.**

---

## 8. Audit trail

Every mutation is recorded through a single service (`services/audit.py`) with:

- Who acted (user id and name at the time of acting)
- What action
- Which entity and its identifier
- A plain-language summary
- Complete **before** and **after** state as JSON
- UTC timestamp, indexed

Thirteen action types are logged, covering login, upload, validation, matching,
row edits, row resolutions, approval, rejection, deletion, automation start and
finish, resume, retry, and settings changes.

The audit log is **append-only in practice** — no endpoint updates or deletes an
entry. Deleting a batch removes the batch, not its audit history.

Exportable as CSV with the applied filters, for the examination cell's own
records.

**Caveat:** audit entries contain the marks themselves in the before/after
state. This is correct for an audit trail — it is the point — but it means audit
access is equivalent to marks access, and should be restricted accordingly once
role enforcement is added.

---

## 9. Screenshots and artifacts

The automation captures a screenshot per record as evidence of what was entered.

These images contain student names, enrollment numbers and marks.

- Served only through an authenticated endpoint.
- Filename reduced to a bare basename; `.png` only; the resolved path must sit
  inside that run's own directory — path traversal is blocked.
- The web app fetches them as authenticated blobs, because an `<img src>` cannot
  carry a bearer token.
- Cached privately for five minutes, never by shared proxies.

Original uploaded files are retained verbatim so the audit trail can prove what
the faculty member actually submitted.

---

## 10. Chrome extension

| Property | Detail |
|---|---|
| Permissions | `storage`, `scripting`, `activeTab`, `tabs` — no broad host access |
| Host permissions | Only `localhost:8000` (the API) and `localhost:9000` (the portal) |
| Content script scope | Injected **only** on the portal origin, nowhere else |
| Credential exposure | None — the content script holds no token |
| Submission | No code path clicks Final Submit; it fills fields and highlights the button |
| Sheet verification | Refuses to fill if the open sheet does not match the batch's course |
| Reporting | Every filled record is posted back and audited identically to the server engine |

The extension deliberately does **not** request `<all_urls>` or persistent
background access. Host permissions must be narrowed to the institution's real
portal domain before any real deployment.

---

## 11. Input validation and injection

| Vector | Control |
|---|---|
| SQL injection | SQLAlchemy ORM with parameterised queries throughout; no string-built SQL |
| Uploaded file content | Re-parsed server-side with `openpyxl`; the browser's parse is never trusted |
| Malformed spreadsheet | Rejected with a typed error, not a stack trace |
| Oversized upload | Row cap enforced (default 500, configurable) |
| Path traversal | Basename-only plus resolved-parent check on artifacts |
| Bad regex in settings | An invalid enrollment pattern falls back to the default rather than failing every upload |
| Cross-origin | CORS restricted to localhost and the extension origin |
| XSS | React escapes by default; no `dangerouslySetInnerHTML` anywhere in the codebase |

The client-side parse exists for preview speed only. Every value that reaches
the database is derived from the stored file, re-read on the server.

---

## 12. Error handling

Five global exception handlers ensure that:

- No stack trace, file path or query ever reaches a client.
- Unexpected failures return a generic message plus an incident UUID.
- The full detail is logged server-side against that UUID.
- Every error uses one envelope:
  `{"success": false, "message": "...", "error_code": "...", "detail": "..."}`

---

## 13. Known gaps before production

Stated openly. Each is a genuine finding a security review would raise.

| # | Gap | Risk | Fix |
|---|---|---|---|
| 1 | Passwords hashed with salted SHA-256 | Fast to brute-force offline if the database is stolen | Move to `bcrypt` or `argon2id` |
| 2 | `SECRET_KEY` has a hardcoded fallback | A known secret means forgeable tokens | Require it from the environment; refuse to start without it |
| 3 | Portal password stored in plaintext in `app_settings` | Database read exposes the portal login | Encrypt at rest, or prefer the extension path which stores nothing |
| 4 | No role-based route restriction | Any signed-in user reads every batch and the whole audit log | Enforce role checks per route; scope batches to their uploader |
| 5 | Demo credentials in the repository | Publicly known logins | Change before any deployment; remove from documentation |
| 6 | No HTTPS in the default setup | Tokens and marks travel in the clear on the network | Terminate TLS at a reverse proxy |
| 7 | No rate limiting on login | Online password guessing is unthrottled | Add attempt limiting and lockout |
| 8 | SQLite single file | No encryption at rest; a copied file is a full data breach | Filesystem encryption, or migrate to an encrypted database |
| 9 | No rollback of submitted marks | A wrong mark, once submitted, must be corrected on the portal directly | Deliberate — see below |

**On gap 9.** Rollback is absent by design, not by oversight. Once marks are
submitted they form the university's official record; reversing them is an
examination-cell policy decision, not something application software should do
unilaterally. Recovery — resuming a stopped run from its checkpoint, retrying
failed records — is fully implemented.

---

## 14. Deployment checklist

Before this system touches real student data:

- [ ] Replace SHA-256 password hashing with `bcrypt` or `argon2id`
- [ ] Set `SECRET_KEY` from the environment; fail to start if absent
- [ ] Change every demo credential and remove them from documentation
- [ ] Encrypt the portal password at rest, or use the extension path only
- [ ] Enforce role-based access on batch and audit routes
- [ ] Serve over HTTPS with a valid certificate
- [ ] Add rate limiting to `/api/auth/login`
- [ ] Narrow extension host permissions to the real portal domain
- [ ] Enable filesystem encryption on the database and artifacts directories
- [ ] Agree a retention period for uploads and screenshots, and automate deletion
- [ ] Obtain examination-cell sign-off on who may read the audit log
- [ ] Restrict the server to the institutional network or VPN

---

## 15. Data retention and deletion

**Current behaviour.** Nothing is deleted automatically. Uploads, screenshots
and audit entries persist until removed manually.

**Deleting a batch** removes the batch and its rows. It does **not** remove the
audit entries describing what was done to it — that is intentional, since the
audit trail exists precisely to survive the deletion of what it describes.

**Recommended policy** for a real deployment, to be set by the institution:

| Artifact | Suggested retention |
|---|---|
| Uploaded source files | One academic year |
| Run screenshots | One semester after result declaration |
| Audit logs | As long as the marks themselves are retained |
| Session tokens | 12 hours (already enforced) |

Screenshots are the largest privacy surface relative to their usefulness, and
are the first thing to expire.

---

## 16. Incident response

If a marks-related incident is suspected:

1. **Establish what was submitted.** The processing report for the batch lists
   every record, the portal acknowledgement reference, and who approved it.
2. **Establish who did what.** Filter the audit log by batch, actor or date
   range and expand the before/after state of each entry.
3. **Establish what the portal actually showed.** Run screenshots capture the
   portal at the moment of each entry.
4. **Export the evidence.** Audit CSV export honours the applied filters.
5. **Correct the record.** Corrections are made on the portal directly, through
   the examination cell's normal process, and a fresh batch documents the
   correction.

Every one of these steps uses data the system already retains. No additional
forensic tooling is required.

---

## Summary

The system is built around one principle: **no mark reaches the portal that a
person did not explicitly approve**, and every action is attributable.

For a local, single-institution deployment behind an institutional network, the
current controls are proportionate. For internet exposure or multi-institution
use, the nine gaps in [section 13](#13-known-gaps-before-production) must be
closed first — particularly password hashing, secret management and role
enforcement.

This document is deliberately explicit about what is missing. A security
document that claims no weaknesses is not a security document.
