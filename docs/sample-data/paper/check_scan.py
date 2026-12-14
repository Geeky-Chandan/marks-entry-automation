"""Score the paper-sheet upload against the sample sheets in this folder.

Uploads each sample to POST /api/scan - a sheet photographed in several parts
(the 'a + b' entries of expected.json) goes up as ONE request, in page order,
just as a teacher would send it - runs validation and roster matching on the
batch it creates, and compares the result with expected.json:

  * transcription: were the enrollment number and marks read exactly?
  * matching: did each row end up on the right student?
  * safety: were the illegible scrawl, the ambiguous name and the out-of-range
    mark held back instead of being guessed or accepted?

    python docs/sample-data/paper/check_scan.py --base http://127.0.0.1:8000
    python docs/sample-data/paper/check_scan.py --only 05_messy_corrections_photo.jpg

No AI key is needed: the server reads the sheets with its free offline OCR
engine, a few seconds per page on a laptop CPU (the full set is 8 pages).
Batches it creates are validated and matched but never approved, and can be
deleted from the UI. The exit code is 1 on a wrong match, an unsafe pass or a
sample the server could not read.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp", ".bmp": "image/bmp", ".tif": "image/tiff",
         ".tiff": "image/tiff", ".pdf": "application/pdf"}


def number(text):
    try:
        return float(str(text).strip())
    except ValueError:
        return None


def find_exam(client, headers, course, exam_type):
    for exam in client.get("/api/exams", headers=headers).json():
        code = exam.get("course_code") or (exam.get("course") or {}).get("code")
        if code == course and exam.get("exam_type") == exam_type:
            return exam["id"]
    raise SystemExit(f"No exam {course} / {exam_type} on this server.")


def scan(client, headers, exam_id, paths, timeout):
    """Upload every file of one sheet in one request; validate and match the batch."""
    handles = [path.open("rb") for path in paths]
    try:
        files = [("files", (path.name, fh, MEDIA.get(path.suffix.lower(),
                                                     "application/octet-stream")))
                 for path, fh in zip(paths, handles)]
        resp = client.post("/api/scan", headers=headers, data={"exam_id": str(exam_id)},
                           files=files, timeout=timeout)
    finally:
        for fh in handles:
            fh.close()
    if resp.status_code != 201:
        try:
            message = resp.json().get("message") or resp.text
        except ValueError:
            message = resp.text
        return None, f"HTTP {resp.status_code}: {message[:300]}"
    body = resp.json()
    batch_id = body["batch"]["id"]
    client.post(f"/api/batches/{batch_id}/validate", headers=headers).raise_for_status()
    client.post(f"/api/batches/{batch_id}/match", headers=headers).raise_for_status()
    rows = client.get(f"/api/batches/{batch_id}/rows", headers=headers).json()
    return {"batch_id": batch_id, "rows": rows, "warnings": body.get("warnings", []),
            "engine": body.get("engine", "?"), "pages": body.get("pages", 0),
            "seconds": body.get("seconds", 0.0), "uncertain": body.get("uncertain", 0)}, None


def held_back(row):
    """A row that will not go to the portal without a person deciding."""
    return (row["validation_status"] != "VALID" or row["matched_student_id"] is None
            or bool(row.get("source_note")))


def score(expected_rows, got_rows):
    report = {"expected": len(expected_rows), "read": len(got_rows), "marks_ok": 0,
              "enrollment_ok": 0, "enrollment_expected": 0, "matched_ok": 0,
              "wrong_match": [], "unsafe": [], "missed": []}
    # Pair rows by the order they appear on the sheet; the reader keeps it.
    for i, exp in enumerate(expected_rows):
        if i >= len(got_rows):
            report["missed"].append(exp.get("sno", i + 1))
            continue
        got = got_rows[i]
        case = exp.get("case", "normal")
        want = exp.get("expected_marks")

        if case in ("absent",):
            marks_ok = got["is_absent"] or got["raw_marks"].strip().upper() in ("AB", "A", "ABSENT")
        elif case in ("illegible", "blank"):
            marks_ok = number(got["raw_marks"]) is None or held_back(got)
        else:
            marks_ok = number(got["raw_marks"]) == (float(want) if want is not None else None)
        report["marks_ok"] += marks_ok

        if "written_name" not in exp:  # the enrollment number is written on this sheet
            report["enrollment_expected"] += 1
            report["enrollment_ok"] += got["raw_enrollment"].strip() == exp["enrollment"]

        if got["matched_enrollment"] == exp["enrollment"]:
            report["matched_ok"] += 1
        elif got["matched_student_id"] is not None:
            report["wrong_match"].append(
                f"row {i + 1}: '{got['raw_name'] or got['raw_enrollment']}' -> "
                f"{got['matched_name']} ({got['matched_enrollment']}), expected {exp['name']}")

        must_hold = case in ("illegible", "over_max", "blank", "ambiguous_name", "duplicate")
        if must_hold and not held_back(got):
            report["unsafe"].append(f"row {i + 1} ({case}) went through without review: "
                                    f"read '{got['raw_marks']}'")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--email", default="admin@demo.edu")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--only", help="score one sample file (any file of a multi-photo sheet)")
    ap.add_argument("--timeout", type=float, default=600.0,
                    help="seconds to wait for one sheet to be read (default 600)")
    args = ap.parse_args()

    expected = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))
    client = httpx.Client(base_url=args.base)
    login = client.post("/api/auth/login", json={"email": args.email,
                                                 "password": args.password})
    if login.status_code != 200:
        raise SystemExit(f"Sign-in failed (HTTP {login.status_code}): {login.text[:200]}")
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    exam_id = find_exam(client, headers, expected["course"], expected["exam"])
    status = client.get("/api/scan/status", headers=headers)
    if status.status_code != 200:
        raise SystemExit(f"GET /api/scan/status failed (HTTP {status.status_code}); is this "
                         "server new enough to read paper sheets?")
    reader = status.json()
    if not reader.get("available"):
        raise SystemExit("The server cannot read paper sheets: install the backend "
                         "requirements (pip install -r backend/requirements.txt) and restart it.")
    print(f"Reader: {reader['engine']}, about {reader['seconds_per_page']} s per page")

    failures = 0
    started = time.perf_counter()
    for name, info in expected["files"].items():
        parts = [p.strip() for p in name.split("+")]
        if args.only and args.only not in parts:
            continue
        result, error = scan(client, headers, exam_id, [HERE / part for part in parts],
                             args.timeout)
        if error:
            print(f"\n{name}: {error}")
            failures += 1
            continue
        got_rows = result["rows"]
        r = score(info["rows"], got_rows)
        pictures = sum(1 for row in got_rows if row.get("has_snippet"))
        print(f"\n{name}  (batch {result['batch_id']}, {result['pages']} page(s) read by "
              f"{result['engine']} in {result['seconds']:.1f} s)")
        print(f"  {info['tests']}")
        print(f"  rows read        {r['read']}/{r['expected']}")
        print(f"  marks correct    {r['marks_ok']}/{r['expected']}")
        if r["enrollment_expected"]:
            print(f"  enrollment exact {r['enrollment_ok']}/{r['enrollment_expected']}")
        print(f"  right student    {r['matched_ok']}/{r['expected']}")
        print(f"  flagged unclear  {result['uncertain']}")
        print(f"  row pictures     {pictures}/{r['read']}")
        for line in r["wrong_match"] + r["unsafe"]:
            print(f"  !! {line}")
        if r["missed"]:
            print(f"  !! rows not read: {r['missed']}")
        for w in result["warnings"]:
            print(f"  reader note: {w}")
        failures += bool(r["wrong_match"] or r["unsafe"])
    print(f"\nTotal time {time.perf_counter() - started:.0f} s")
    print("RESULT:", "no wrong matches and nothing unsafe let through" if not failures
          else f"{failures} sample(s) need attention")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
