"""Wait until an automation run reaches a status. CI helper.

    python .github/scripts/wait-for-run-status.py <marks.db> <run id> <STATUS> [timeout s]

Used by the crash-recovery step: the backend's recovery sweep runs every
30 s and marks a run INTERRUPTED once its heartbeat is older than 60 s, so
the time to wait varies. This reads the run's status straight from the
backend's SQLite file every 2 s (no API token needed) and exits 0 as soon as
the status is reached, or 1 when the timeout (default 120 s) runs out.
"""
import sqlite3
import sys
import time


def read_status(db_path: str, run_id: int) -> str:
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            row = conn.execute("SELECT status FROM automation_runs WHERE id = ?",
                               (run_id,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"unreadable ({exc})"
    return row[0] if row else "missing"


def main() -> int:
    if len(sys.argv) not in (4, 5):
        print(__doc__.strip().splitlines()[2].strip())
        return 2
    db_path, run_id, wanted = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    timeout = float(sys.argv[4]) if len(sys.argv) == 5 else 120.0
    started = time.monotonic()
    while True:
        status = read_status(db_path, run_id)
        waited = time.monotonic() - started
        if status == wanted:
            print(f"run #{run_id} is {wanted} after {waited:.0f} s", flush=True)
            return 0
        if waited >= timeout:
            print(f"run #{run_id} is still {status} after {waited:.0f} s "
                  f"(waited for {wanted})", flush=True)
            return 1
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
