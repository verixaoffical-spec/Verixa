"""T-068 Jira Board (ported from the Codegeist build).

Asserts:
  1. tests/test_jira_board.py against a small Jira with a real workflow: connecting reads the statuses and every task
     (paged), changes in Jira follow, a failed read keeps the tasks and says why; bugs are filed in the sprint and the
     first status with the screenshot, never twice while open; a task moves to Done only when all related tests ran and
     passed, never on a failure, a skip or a test left out; switched off nothing is written; Jira MCP moves and files,
     the REST API when it refuses; disconnecting forgets the board.
  2. Tickets, Run Now and the critical flows still pass with the board's hooks in place.
  3. Migration 0013 creates jira_boards and jira_tasks after 0012; removing a project removes its board.
  4. The rail opens the Jira Board (no more "coming soon"), its page has the settings, and the docs describe it.
  Negative: in 1, a failing related test never moves a task, and with both switches off nothing reaches Jira.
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


def tests(modules: list[str], at_least: int) -> None:
    r = subprocess.run([py, "-m", "unittest", *modules], cwd=ROOT, capture_output=True, text=True, timeout=1200)
    ran = int((re.search(r"Ran (\d+) tests", r.stderr) or [0, 0])[1])
    ok(f"{' '.join(modules)}: {ran} tests pass", r.returncode == 0 and ran >= at_least, r.stderr.strip().splitlines()[-1] if r.stderr else "")


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


tests(["tests.test_jira_board"], 23)
tests(["tests.test_tickets", "tests.test_run_now", "tests.test_jira_filing", "tests.test_jira_mcp"], 40)
mig = read("backend/migrations/versions/0013_jira_board_t_068.py")
ok("migration 0013 creates jira_boards and jira_tasks after 0012", "'jira_boards'" in mig and "'jira_tasks'" in mig and "down_revision = '0012'" in mig)
ok("removing a project removes its board", "delete(JiraBoard)" in read("backend/api.py") and "delete(JiraTask)" in read("backend/api.py"))
ok("each Run Now press updates the board", "jira_board.after_run" in read("backend/test_service.py"))
rail = read("frontend/src/dashboard/Rail.tsx")
ok("the rail opens the Jira Board, nothing is 'coming soon'", "item('jira', 'Jira Board'" in rail and "ComingSoon" not in rail)
page = read("frontend/src/dashboard/JiraView.tsx")
ok("the board page has the methodology and both switches", all(w in page for w in ("Kanban", "Scrum", "auto_file", "auto_done", "Jira MCP")))
ok("README and user guide describe it", "Jira Board" in read("README.md") and "## Jira Board" in read("docs/USER_GUIDE.md"))

print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
