"""T-065 Jira MCP (optional): approved bugs filed through Atlassian's MCP server, the REST API otherwise.

Asserts:
  1. tests/test_jira_mcp.py: the sign in (dynamic client registration, PKCE S256, the MCP server as resource), tokens
     stored encrypted and renewed once, an approved bug created with createJiraIssue and not with the REST API, the REST
     API used without the link or when MCP refuses, nothing filed without gate 3, a wrong state links nothing, only
     https addresses on atlassian.com are called, signed out gets 401.
  2. tests/test_jira_filing.py still passes, with a project that has no Bug type getting a Task labelled bug.
  3. Migration 0011 creates jira_mcp_links, the table deleting an account clears, and the session tells the page.
  4. The Connect page offers Connect Jira MCP and Disconnect, and the README and user guide mention it.
  Negative: with the MCP link removed the same filing goes through the REST API (in 1), and a gate other than ticket
  files nothing (in 1).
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


def tests(module: str, at_least: int) -> None:
    r = subprocess.run([py, "-m", "unittest", module], cwd=ROOT, capture_output=True, text=True, timeout=600)
    ran = int((re.search(r"Ran (\d+) tests", r.stderr) or [0, 0])[1])
    ok(f"{module}: {ran} tests pass", r.returncode == 0 and ran >= at_least, r.stderr.strip().splitlines()[-1] if r.stderr else "")


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


tests("tests.test_jira_mcp", 8)
tests("tests.test_jira_filing", 1)
ok("a project without a Bug type gets a Task labelled bug is tested", "test_a_project_without_a_bug_type_gets_a_task_labelled_bug" in read("tests/test_jira_filing.py"))
mig = read("backend/migrations/versions/0011_jira_mcp_t_065.py")
ok("migration 0011 creates jira_mcp_links after 0010", "create_table(\n        'jira_mcp_links'" in mig and "down_revision = '0010'" in mig)
ok("deleting an account clears its MCP sign in", "delete(JiraMcpLink)" in read("backend/profile.py"))
ok("the session tells the page whether MCP is connected", '"mcp": db.get(JiraMcpLink' in read("backend/api.py"))
page = read("frontend/src/dashboard/ConnectView.tsx")
ok("the Connect page offers Connect Jira MCP and Disconnect", "/api/jira/mcp/connect" in page and "disconnectMcp" in page)
ok("the README and the user guide mention Jira MCP", "Jira MCP" in read("README.md") and "Jira MCP" in read("docs/USER_GUIDE.md"))

print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
