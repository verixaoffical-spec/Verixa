"""T-057 Speed: the dashboard loads less code before its first screen, and the run lists read in a fixed number of queries.

Asserts:
  1. tests/test_speed_api.py: runs and run summaries load in two and three queries whatever the number of runs, with the
     same answer as one run at a time (fixed expected values, not the new code compared with itself).
  2. A fresh build (scripts/perf/bundle_report.mjs): the dashboard page loads at most 80% of the JavaScript it loaded before
     T-057 (scripts/perf/before.json), and its styles stay within 2% of their size then
     (T-057 changed no style; later tasks may add a little).
  3. Risk Analysis, Test Runs and Agent Workflow are their own files and none of them is loaded before the first screen.
  4. Each of the three lazy views has its own error boundary, so a failed download shows Reload, not a blank dashboard.
  Negative: the dashboard as it was before T-057 fails check 2.
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
py = next((str(ROOT / p) for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (ROOT / p).exists()), sys.executable)
PAGE = "verixa_prototype.html"
LAZY = ("RiskView", "TestsView", "AgentsView")
fails: list[str] = []


def ok(name: str, good: bool, detail: str = "") -> None:
    print(("ok   " if good else "FAIL ") + name + (f": {detail}" if detail else ""))
    if not good:
        fails.append(name)


def small_enough(page: dict, before: dict) -> bool:
    return page["js"]["raw"] <= 0.8 * before["js"]["raw"] and page["css"]["raw"] <= 1.02 * before["css"]["raw"]


r = subprocess.run([py, "-m", "unittest", "tests.test_speed_api"], cwd=ROOT, capture_output=True, text=True, timeout=600)
ok("run lists: fixed number of queries, same answers", r.returncode == 0 and "Ran 2 tests" in r.stderr, r.stderr.strip().splitlines()[-1])

before = json.loads((ROOT / "scripts/perf/before.json").read_text(encoding="utf-8"))["pages"][PAGE]
with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "bundle.json"
    b = subprocess.run(["node", "scripts/perf/bundle_report.mjs", "--out", str(out)], cwd=ROOT, capture_output=True, text=True,
                       timeout=600, shell=sys.platform == "win32")
    report = json.loads(out.read_text(encoding="utf-8")) if b.returncode == 0 and out.exists() else None
ok("fresh build and bundle report", report is not None, "" if report else (b.stdout + b.stderr)[-300:])
if report:
    page = report["pages"][PAGE]
    ok("dashboard JS at most 80% of before, CSS within 2%", small_enough(page, before),
       f"JS {page['js']['raw'] / 1024:.1f} KB (was {before['js']['raw'] / 1024:.1f}), CSS {page['css']['raw']} (was {before['css']['raw']})")
    first = " ".join(page["files"])
    chunks = " ".join(report["chunks"])
    ok("heavy views are separate files, not loaded first", all(v in chunks and v not in first for v in LAZY),
       ", ".join(f"{v}: {'own file' if v in chunks else 'missing'}" for v in LAZY))

app = (ROOT / "frontend/src/dashboard/App.tsx").read_text(encoding="utf-8")
bounded = {v: bool(re.search(rf"<ViewError hidden=\{{view !== '{key}'\}}>", app)) for v, key in zip(LAZY, ("risk", "tests", "agents"))}
ok("each lazy view has its own error boundary", all(bounded.values()), ", ".join(f"{k}: {v}" for k, v in bounded.items()))

ok("negative: the dashboard before T-057 fails the size check", not small_enough(before, before))

print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
