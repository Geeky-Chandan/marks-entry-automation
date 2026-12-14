# Customisation Guide

Everything about the institution — its name, logo, courses, subjects, faculty,
students and enrollment-number format — lives in **one file**:

```
branding.json          (project root)
```

The backend, the mock examination portal, the web app and the sample-data
generator all read it. Nothing else needs editing.

---

## Quick start

1. Open `branding.json` in any text editor.
2. Change what you need (see the sections below).
3. Save.
4. Delete `backend/marks.db` and `mock-portal/portal.db`.
5. Regenerate the sample files:
   ```
   python docs/sample-data/generate_samples.py
   ```
6. Restart all three services.

Step 4 matters. The database is seeded on first start; if it already exists,
old courses and students stay behind.

---

## 1. Institution name, campus, department

```json
"institution": {
  "name": "GURU GOBIND SINGH INDRAPRASTHA UNIVERSITY",
  "short_name": "GGSIPU EDC",
  "campus": "East Delhi Campus, Surajmal Vihar, Delhi - 110032",
  "department": "Department of Computer Science & Engineering",
  "portal_title": "Controller of Examinations - Internal Assessment Entry System v2.4.1",
  "logo": "logo.png",
  "academic_year": "2025-26"
}
```

| Field | Appears on |
|---|---|
| `name` | Portal masthead, report header, every sample file's title row |
| `short_name` | Web app sidebar, landing header, login panel, portal footer |
| `campus` | Portal masthead, login panel, sample file banners |
| `department` | Landing header, report header |
| `portal_title` | Portal masthead third line |
| `academic_year` | Report header, sample file banners |

---

## 2. The logo

Replace **both** copies with your own PNG, keeping the same filenames:

```
frontend/public/logo.png
mock-portal/static/logo.png
```

A square-ish transparent PNG around 512×512 works best. It renders inside a
circle on the portal and a rounded square in the web app, so avoid text that
runs to the very edge.

If you name it something else, update `"logo"` in `branding.json` — but the
web app path is fixed at `/logo.png`, so keep that filename on the frontend side.

---

## 3. Courses and subjects

```json
"courses": [
  { "code": "CIC-301", "name": "Design and Analysis of Algorithms", "semester": 5 },
  { "code": "CIC-303", "name": "Database Management Systems", "semester": 5 }
]
```

Add, remove or rename freely. `code` is what appears on the portal sheet and in
the dropdowns; keep it short.

---

## 4. Examinations and maximum marks

```json
"exams": [
  { "course": "CIC-301", "exam_type": "Internal Assessment 1", "max_marks": 20 },
  { "course": "CIC-307", "exam_type": "Internal Assessment 1", "max_marks": 50 }
]
```

`course` must match a `code` from the `courses` list exactly.

Keep at least one exam with a different `max_marks` from the others. It proves
the marks-range rule is driven by the selected examination rather than a
constant in the code, and evaluators do ask.

The portal sheet code is generated automatically as `{course}-IA1` or
`{course}-IA2`, depending on whether `exam_type` ends in 1 or 2.

---

## 5. Faculty accounts

```json
"faculty": [
  {
    "name": "Dr. Anjali Verma",
    "email": "faculty@demo.edu",
    "password": "faculty123",
    "role": "faculty",
    "employee_code": "FAC-2041",
    "department": "Computer Science & Engineering"
  }
]
```

`role` must be one of `faculty`, `hod`, `admin`.

If you change an email or password, update the one-click buttons on the login
screen too: `frontend/src/pages/Login.tsx`, the `DEMO_ACCOUNTS` array near the
top. Otherwise those buttons will fill credentials that no longer work.

---

## 6. Students

```json
"students": [
  "Aakash Sharma", "Priya Nair", "Rohan Deshpande"
]
```

Names in order. Student 1 gets enrollment index 1, and so on. Add or remove as
many as you like — 60 is a realistic class size for a demo.

Every student is enrolled in every course, which keeps the demo simple.

---

## 7. Enrollment numbers

There are two ways to supply enrollment numbers, and the system checks the
first before falling back to the second.

**Explicit list (use this for a real roster).** Real enrollment numbers rarely
follow one arithmetic pattern, so list them directly, in the same order as
`students`:

```json
"enrollment": {
  "numbers": ["00119051724", "00219051724", "00319051724"],
  "format": "{index:03d}19051724"
}
```

`students[0]` gets `numbers[0]`, `students[1]` gets `numbers[1]`, and so on.
`numbers` must be the same length as `students`, in the same order.

**Generated pattern (use this for a synthetic demo roster).** Omit `numbers`
entirely, or leave it as an empty list, and every enrollment number is
generated from `format`:

```json
"enrollment": {
  "format": "{index:03d}13302722",
  "example": "00113302722"
}
```

`{index}` is the student's serial number. `{index:03d}` pads it to three digits.

| Pattern | Produces |
|---|---|
| `"{index:03d}13302722"` | `00113302722` (GGSIPU style) |
| `"GIET21CS{index:03d}"` | `GIET21CS001` |
| `"21BCS{index:04d}"` | `21BCS0001` |
| `"2022CSE{index:03d}"` | `2022CSE001` |

Whatever you choose must be 6–20 characters of letters and digits, or the
validator will reject it as a bad format.

**If you change this, regenerate the sample files.** The planted defects in
`02_messy_showcase.xlsx` are built from the pattern — the confusable-character
case, the whitespace case and the duplicate all derive from it automatically.

---

## 8. What is deliberately *not* in branding.json

| Thing | Where to change it | Why |
|---|---|---|
| Matching thresholds (92 / 72 / 62) | **Settings page in the app** | They are tuned at runtime and every change is audited |
| Require-dry-run, headless mode, portal URL | **Settings page** | Same reason |
| Portal login (`examcell` / `portal123`) | `mock-portal/app.py`, `PORTAL_USERS` | It belongs to the portal, not to the institution |
| Validation rules (enrollment pattern, absent notations, half marks, outlier z-score) | **Settings page in the app** | Tuned per examination; every change is audited |

---

## After customising: check it worked

```
python docs/sample-data/generate_samples.py
```

Then start the services and confirm:

- `http://localhost:8000/api/branding` returns your institution
- `http://localhost:9000/login` shows your logo and name
- `http://localhost:5173` shows your short name and logo
- The exam dropdown on the upload page lists your courses
- Row 2 of `docs/sample-data/01_clean_60_students.xlsx` shows your enrollment format

Then run the tests. If you changed the enrollment format, the suites reference
specific roll numbers and will need the same pattern applied:

```
python backend/test_end_to_end.py
```
