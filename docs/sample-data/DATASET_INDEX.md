# Demo Dataset Index — Real Class Roster

This dataset uses the **actual class roster** — 126 real students with their
real enrollment numbers, extracted from an internal assessment sheet for
subject ARI-212. Every sample file below is generated from that same roster,
so what you see on screen during a demo is not a synthetic placeholder — it is
a real class.

Regenerate everything with:

```bash
python docs/sample-data/generate_samples.py
```

All files are deterministic — the numbers below will always match what you see
on screen.

## Seeded institutional data

| Item | Value |
|---|---|
| Students | 126, real names and real enrollment numbers |
| Courses | ARO373 Mobile Application Development · ARI315 Operating System · ARI305 Data Analytics |
| Examinations | 3, one Internal Assessment 1 per course |
| Max marks | 40, all three courses |
| Faculty accounts | Rohit Singh, Ritu Kalonia, Geetanshi, Examination Cell Administrator |

**Note on enrollment numbers:** unlike a synthetic roster, these numbers do
not follow one arithmetic pattern — they are the real numbers as issued. The
system stores them as an explicit list in `branding.json` under
`enrollment.numbers`, matched to `students` by position, rather than
generating them from a formula.

**One data correction made during extraction:** student "Jatin Sehrawat" had a
12-digit enrollment number in the source file (`124119051724`) while every
other student has 11 digits. This was corrected to `12419051724` to match the
roster's format. If this was not a typo in the source, restore the original
value in `branding.json`.

### Examinations

| # | Course | Name | Assessment | Max | Portal sheet |
|---|---|---|---|---|---|
| 1 | ARO373 | Mobile Application Development | Internal Assessment 1 | 40 | `ARO373-IA1` |
| 2 | ARI315 | Operating System | Internal Assessment 1 | 40 | `ARI315-IA1` |
| 3 | ARI305 | Data Analytics | Internal Assessment 1 | 40 | `ARI305-IA1` |

All three share the same maximum this term. If you want a live demonstration
that the range rule follows the selected exam rather than a hardcoded
constant, temporarily set one exam's `max_marks` to a different value in
`branding.json`, regenerate, and it will show immediately.

## The eleven files — every number verified against the running system

| File | Upload against | Proves | Verified result |
|---|---|---|---|
| `01_clean_full_class.xlsx` | ARO373 IA1 | Happy path, full submission | 126 rows · 0 errors · 126 ready · full dry run + live run confirmed working |
| `02_messy_showcase.xlsx` | ARO373 IA1 | **Every defect type — use for the demo** | 129 rows · 6 errors · 2 warnings · 2 anomalies · 116 ready · 5 review · 6 invalid · 2 absent |
| `03_alternate_headers.csv` | ARO373 IA1 | Header auto-detection | 126 rows · 0 errors |
| `04_title_banner_shuffled_columns.xlsx` | ARI305 IA1 | 5-row letterhead, columns out of order | 126 rows · 0 errors |
| `05_absentees_mixed_notation.xlsx` | ARI315 IA1 | 12 notations for absence | 126 rows · 18 absent · 108 ready |
| `06_statistical_anomalies.xlsx` | ARI305 IA1 | Anomaly detection at scale | 126 rows · 120 anomaly flags · 0 errors |
| `07_name_spelling_variants.xlsx` | ARO373 IA1 | 20 spelling variants, zero false flags | 126 rows · 126 ready · 0 review |
| `08_partial_class_78_of_126.xlsx` | ARI315 IA1 | Roster coverage warning | 78 rows · 48 students missing |
| `09_wrong_course_students.xlsx` | ARI305 IA1 | Off-roster records held back | 52 rows · 40 ready · 12 review (fabricated students, none silently accepted) |
| `10_half_marks_precision.xlsx` | ARO373 IA1 | Precision and range rules on a real 40-mark paper | 126 rows · 1 error · 9 warnings · 1 anomaly · 125 ready |
| `11_fifty_mark_paper.xlsx` | ARO373 Mid-Semester Examination (max 50, see below) | The range follows the exam, not a constant; the half-mark switch | 126 rows · 0 errors · 126 ready · 49 marks above 40 (7 full marks) · 42 half marks, all flagged when half marks are switched off |

`students_seed.csv` is the roster export, for reference.

**The 50-mark paper is not seeded.** `11_fifty_mark_paper.xlsx` belongs to an
ARO373 *Mid-Semester Examination* with a maximum of 50 (portal sheet
`ARO373-MSE`). Create it under Admin → Exams before uploading the file; the
same marks against a 40-mark exam fail with `MARKS_ABOVE_MAX`.
`backend/test_rules_and_reports.py` creates it through the admin API when it
is missing and removes it again when it finishes. It is numbered 11 because
`10_` already names the 40-mark precision file. Regenerate only this file
with `python docs/sample-data/generate_samples.py fifty_mark_paper`.

## What is planted in `02_messy_showcase.xlsx` — with exact sheet row numbers

Row numbers below are the **row as it appears in Excel**, so you can open the
file and follow along directly.

| Row | Student | In the file | Outcome |
|---|---|---|---|
| 5 | Bhavya Jain | `OO119051724` / "BHAVYA JAIN" | `O`→`0` folded to `00119051724`, name matches 100% — held briefly for confirmation, then ready |
| 7 | Utpal | `003I9051724` | `I`→`1` folded to `00319051724` — matches, but flagged for a second reason below |
| 8 | Jayant Banati | 44 of 40 | `MARKS_ABOVE_MAX` — blocked |
| 10 | Deepesh Saharan | −5 | `MARKS_NEGATIVE` + `ANOMALY_OUTLIER` — blocked |
| 12 | Harshit Rana | blank | `MARKS_MISSING` — blocked |
| 14 | Ayush Giri | "thirty" | `MARKS_FORMAT` — blocked |
| 16 | Divya Tewari | `AB` | Absent, carried through cleanly |
| 20 | Paras Bhatia | no enrollment | `ENROLLMENT_MISSING` — blocked. Validation gates matching, so this row is never even attempted for a match until fixed |
| **22** | **Nishant** | enrollment correct / name says **"Ojas Sharma"** | **The dangerous case.** Enrollment matches exactly to Nishant. The name in the sheet belongs to a different real student (Ojas Sharma). Name agreement only 41% → held for review |
| 24 | Anuj Shukla | 26.25 | `MARKS_PRECISION` warning, still accepted |
| 26 | Prakhyat Pandey | 2 of 40 | `ANOMALY_OUTLIER` — far below the class mean |
| 35 | Rudra Sharma | "Absent" spelled out | Absent, carried through cleanly |
| 131 | Himanshu Kumar (again) | exact duplicate of row 5's original enrollment | `DUPLICATE_ROW` — caught at **validation**, blocked immediately |
| 132 | Utpal (again) | same enrollment as row 7, typed correctly this time | `MATCH_DUPLICATE_STUDENT` — caught at **matching**, because rows 7 and 132 both resolve to the same person by two different routes |
| 133 | — (fabricated) | `90000051724` / "Suresh Patil" | Not a real student. RapidFuzz finds weak name-only candidates among the 126 real students, so it is held as `MATCH_AMBIGUOUS` rather than silently accepted |

**Row 22 is the single most important row in the demo.** It is the case that
justifies the entire name-verification layer: a roll number can be perfectly
correct and still belong to the wrong person.

**Rows 131 and 132 together demonstrate two different duplicate-detection
mechanisms** in one file — an exact repeated enrollment number is caught
immediately by the validator, while two different-looking enrollment numbers
that resolve to the same student via fuzzy matching are caught only after
matching runs. Worth calling out explicitly if a judge asks "what if someone
just retypes a row a second time, slightly differently?"

Five students — Jayant Banati, Deepesh Saharan, Harshit Rana, Ayush Giri, and
Paras Bhatia — show up under "students on the roster who do not appear in the
file" on the Verification page. This is expected and correct: each of their
only row in the sheet has a blocking validation error, so the system never
attempts to match them until a human fixes the value. This is worth explaining
if asked — it demonstrates that validation gates matching, not a data gap.
