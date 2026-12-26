"""T-067 GitHub: comment on pull requests (optional).

Asserts:
  1. tests/test_pr_comment.py: off by default nothing is written; switched on, an analysis writes one comment under the
     pull request and the next analysis edits it (someone else's comment untouched); secrets are hidden; a failed
     analysis is not commented; GitHub out of reach raises nothing; the switch needs a sign in and the app's own origin,
     and the session shows it.
  2. The analysis calls it after saving a finished result, and migration 0012 adds projects.pr_comments off by default.
  3. The Connect page shows the switch under GitHub features, and the README and user guide mention it.
  Negative: in 1, switched off nothing reaches GitHub, and a page of another origin cannot switch it.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
py = next((str(ROOT / p) for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (ROOT / p).exists()), sys.executable)
fails: list[str] = []


def ok(name: str, good: bool, detail: str = "") -> None:
    print(("ok   " if good else "FAIL ") + name + (f": {detail}" if detail and not good else ""))
    if not good:
        fails.append(name)


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


r = subprocess.run([py, "-m", "unittest", "tests.test_pr_comment"], cwd=ROOT, capture_output=True, text=True, timeout=600)
ran = int((re.search(r"Ran (\d+) tests", r.stderr) or [0, 0])[1])
ok(f"tests.test_pr_comment: {ran} tests pass", r.returncode == 0 and ran >= 6, r.stderr.strip().splitlines()[-1] if r.stderr else "")
ok("the analysis comments after saving a finished result", "await asyncio.to_thread(post_risk, row_id)" in read("backend/analysis_service.py"))
mig = read("backend/migrations/versions/0012_pr_comments_t_067.py")
ok("migration 0012 adds projects.pr_comments, off by default", "'pr_comments'" in mig and "server_default=sa.text('false')" in mig and "down_revision = '0011'" in mig)
page = read("frontend/src/dashboard/ConnectView.tsx")
ok("the Connect page has the switch under GitHub features", "GitHub features" in page and "setPrComments" in page)
ok("the README and the user guide mention it", "Comment on pull requests" in read("docs/USER_GUIDE.md") and "comment on pull requests" in read("README.md"))

print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
