"""Phase 1 proof: breaks each critical flow on purpose and expects tests/test_critical_flows.py to fail.

    python scripts/verify/break_flows.py        exit code 0 when every break was noticed

A break is one changed line, put in while Python loads the module, so no file in the project is ever edited. A break
only counts when the test ran and failed: a line that is no longer in the code, or a test that could not start, is an
error. Every process has its own SQLite database (tests/__init__.py).
"""
import importlib.machinery
import os
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SIGNUP, CONNECT = "SignUpAndLogInFlow", "ConnectFlow"
SCORE, RUN = "PullRequestScoringFlow", "RunNowAndJiraFlow.test_run_now_finds_the_bug_and_the_approved_ticket_reaches_jira"
BREAKS = {
    "log in accepts any password": (SIGNUP, "backend/accounts.py",
                                    "        return _ARGON2.verify(stored or _NOBODY, password) and bool(stored)",
                                    "        return True"),  # Argon2: every new password; scrypt is only for old hashes
    "log out keeps the session": (SIGNUP, "backend/auth.py", "    request.session.clear()\n    return Response(status_code=204)",
                                  "    user and request.session.update(ver=user.session_version)\n    return Response(status_code=204)"),
    "the sign in callback skips its state check": (CONNECT, "backend/auth.py",
                                                   'bool(state) and state == request.session.pop("oauth_state", None)', "True"),
    "GitHub tokens are stored as plain text": (CONNECT, "backend/integrations.py",
                                               'user.github_token = seal(tokens["access_token"])',
                                               'user.github_token = tokens["access_token"]'),
    "the webhook is created without our secret": (CONNECT, "backend/integrations.py", '"secret": settings.webhook_secret', '"secret": "x"'),
    "any webhook signature is accepted": (SCORE, "backend/security.py",
                                          "return hmac.compare_digest(expected.encode(), header.encode())", "return True"),
    "new pull requests are not scored": (SCORE, "backend/analysis_service.py", 'HANDLED_ACTIONS = {"opened", ', "HANDLED_ACTIONS = {"),
    "Run Now records the press but runs nothing": (RUN, "backend/runs_api.py", "        test_service.start(",
                                                   "        test_service.RUNNING.discard(key)\n        (lambda *_: None)("),
    "real bugs get no ticket draft": (RUN, "backend/test_service.py", "        if bugs:  # T-072", "        if False:  # T-072"),
    "an approved ticket is not sent to Jira": (RUN, "backend/tickets_api.py",
                                               "        filed = jira_filing.file_approved(",
                                               "        filed = (lambda *_: jira_filing.FiledIssue(key='QA-1', url='https://x', filed_by='x'))("),
}


def child(name: str) -> None:
    test, file, old, new = BREAKS[name]
    target, load = str(ROOT / file), importlib.machinery.SourceFileLoader.get_code
    done = []

    def get_code(self, fullname):
        path = self.get_filename(fullname)
        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(target):
            return load(self, fullname)
        source = Path(path).read_text(encoding="utf-8")
        if source.count(old) != 1:
            sys.exit(f"BREAK OUT OF DATE: {file} has this line {source.count(old)} times")
        done.append(path)
        return compile(source.replace(old, new), path, "exec")

    importlib.machinery.SourceFileLoader.get_code = get_code  # type: ignore[method-assign]
    sys.path.insert(0, str(ROOT))
    result = unittest.TextTestRunner(verbosity=0).run(unittest.defaultTestLoader.loadTestsFromName(f"tests.test_critical_flows.{test}"))
    print(f"RESULT broken={bool(done)} ran={result.testsRun} failed={len(result.failures)} errors={len(result.errors)}")


def noticed(name: str) -> tuple[bool, str]:
    r = subprocess.run([sys.executable, __file__, name], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=400, env={**os.environ, "PYTHONUTF8": "1", "TEST_DATABASE_URL": ""})
    out = r.stdout + r.stderr
    found = re.search(r"RESULT broken=(\w+) ran=(\d+) failed=(\d+) errors=(\d+)", out)
    ok = bool(found and found[1] == "True" and int(found[3]) > 0 and int(found[4]) == 0)
    why = re.findall(r"^(?:AssertionError|\w+Error): .*", out, re.M)
    return ok, (why[0] if why else out[-500:])[:160]


if __name__ == "__main__":
    if len(sys.argv) > 1:
        child(sys.argv[1])
        sys.exit()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(noticed, BREAKS))
    for break_name, (ok, why) in zip(BREAKS, results):
        print(f"{'ok   noticed' if ok else 'FAIL missed '}: {break_name}\n                {why}")
    sys.exit(0 if all(ok for ok, _ in results) else 1)
