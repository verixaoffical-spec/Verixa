"""T-056 Many people at once: requests wait for a database slot, analyses and test runs go a few at a time, answers are kept.

Asserts:
  1. tests/test_capacity.py: five times more requests than connections all get an answer; a request waiting for GitHub keeps
     no slot; analyses and test runs never go past their limit and none is lost; the login throttle's memory is bounded.
  2. tests/test_answers.py: a kept answer is used only while the database says nothing changed.
     Negatives: two accounts on one repository never share an answer; a change shows at once; signed out gets 401.
  3. scripts/perf/load_test.py on the real server, 25 and 100 people at once: no error, no other account's data, 20 saves
     of one file at once have exactly one winner, every value saved is in the database afterwards.
     Set LOAD_DATABASE_URL to an empty local PostgreSQL database to run it there instead of on SQLite.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
py = next((str(ROOT / p) for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (ROOT / p).exists()), sys.executable)
fails: list[str] = []


def check(name: str, args: list[str], want: str) -> None:
    r = subprocess.run([py, *args], cwd=ROOT, capture_output=True, text=True, timeout=600)
    ok = r.returncode == 0 and want in r.stdout + r.stderr
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)
    if not ok or "load" in name:
        print("\n".join(line for line in (r.stdout + ("" if ok else r.stderr)).splitlines()[-12:]))


check("capacity: everyone gets an answer, limits hold", ["-m", "unittest", "tests.test_capacity"], "Ran 6 tests")
check("kept answers: never old, never someone else's", ["-m", "unittest", "tests.test_answers"], "Ran 4 tests")
url = os.environ.get("LOAD_DATABASE_URL", "")
check(f"load on {'PostgreSQL' if url else 'SQLite'}: 25 and 100 people at once",
      ["scripts/perf/load_test.py", "--users", "25,100", "--seconds", "8", *(["--database-url", url] if url else [])], "PASS")
print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
