"""Load demo data into a running stack through the public API.

  python scripts/demo/prepare_demo.py --base http://127.0.0.1:8700 --portal http://127.0.0.1:9700

Creates: a matched spreadsheet batch (ready to approve on camera) and a
scanned paper batch (05, the messy sheet) that has rows held for review.
"""
import argparse
import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "docs" / "sample-data"

ap = argparse.ArgumentParser()
ap.add_argument("--base", default="http://127.0.0.1:8700")
ap.add_argument("--portal", default="http://127.0.0.1:9700")
a = ap.parse_args()

api = httpx.Client(base_url=a.base, timeout=600)
tok = api.post("/api/auth/login", json={"email": "admin@demo.edu", "password": "admin123"}).json()["token"]
H = {"Authorization": "Bearer " + tok}

api.put("/api/settings", headers=H, json={"values": {
    "automation_video": "true", "automation_retry_attempts": "5",
    "automation_type_delay_ms": "8"}}).raise_for_status()

def code(e):
    return e.get("course_code") or (e.get("course") or {}).get("code")


exam = next(e for e in api.get("/api/exams", headers=H).json()
            if code(e) == "ARO373" and e["exam_type"] in ("IA1", "Internal Assessment 1"))
print("exam", exam["id"], code(exam), exam["exam_type"])


def finish(bid):
    api.post(f"/api/batches/{bid}/validate", headers=H).raise_for_status()
    b = api.post(f"/api/batches/{bid}/match", headers=H).json()
    print(f"batch {bid}: {b['status']}")
    return b


f = SAMPLES / "01_clean_full_class.xlsx"
b = api.post("/api/batches", headers=H, data={"exam_id": str(exam["id"])},
             files={"file": (f.name, f.read_bytes())}).json()
finish(b["id"])

f = SAMPLES / "paper" / "05_messy_corrections_photo.jpg"
r = api.post("/api/scan", headers=H, data={"exam_id": str(exam["id"])},
             files=[("files", (f.name, f.read_bytes(), "image/jpeg"))])
r.raise_for_status()
finish(r.json()["batch"]["id"])
print(json.dumps({"exam_id": exam["id"]}))
