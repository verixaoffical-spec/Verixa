"""GitHub reads for the Analysis Agent.

Reused from multi-agents/github_client.py. One change for the consolidated app: every function
takes an optional `token`. In multi-agents the token came from a single GITHUB_TOKEN env var; here
each account has its own OAuth token, stored encrypted in `users.github_token`, so the caller
passes the decrypted token in. GITHUB_TOKEN stays as the fallback for scripts and local testing.

`create_webhook` from the original file is not included: the consolidated app creates webhooks
through backend/integrations.py (`ensure_webhook`), which already runs on the user's OAuth token.
"""
import hashlib
import hmac
import os
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

API = "https://api.github.com"


def _headers(token: str | None = None) -> dict:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = token or os.getenv("GITHUB_TOKEN")
    if token:  # without one GitHub still answers for public repositories, but refuses an empty Bearer
        headers["Authorization"] = f"Bearer {token}"
    return headers


# T-055: one dropped connection, 502 or short rate limit no longer fails a whole analysis
TRIES = 3
MAX_WAIT = 30     # seconds. GitHub's hourly limit can ask for most of an hour: that is an error, not a wait
READ_LIMIT = 120  # seconds for one whole read (every page and every wait), checked before each request


def _wait(r: httpx.Response, tried: int) -> float | None:
    """Seconds to wait before asking again, or None when asking again would not help (404, 401, no permission)."""
    if r.status_code in (500, 502, 503, 504):
        return 2 ** tried
    if r.status_code not in (403, 429):
        return None
    after, reset = r.headers.get("retry-after", ""), r.headers.get("x-ratelimit-reset", "")
    if after.isdigit():
        return int(after)
    if r.headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
        return max(int(reset) - time.time(), 0) + 1
    return 2 ** tried if r.status_code == 429 else None


def deadline() -> float:
    return time.monotonic() + READ_LIMIT


def get(c: httpx.Client, url: str, until: float, params: dict | None = None) -> httpx.Response:
    """A GitHub read that is tried again when that can help. Raises on an error answer, and once `until` has passed."""
    for tried in range(TRIES):
        if time.monotonic() > until:
            raise httpx.ReadTimeout(f"GitHub took longer than {READ_LIMIT} seconds")
        try:
            r = c.get(url, params=params)
            wait = _wait(r, tried)
        except httpx.TransportError:
            if tried == TRIES - 1:
                raise
            time.sleep(2 ** tried)
            continue
        if wait is None or wait > MAX_WAIT or tried == TRIES - 1:
            break
        time.sleep(wait)
    r.raise_for_status()
    return r


def verify_signature(body: bytes, signature: str | None) -> bool:
    """Checks the X-Hub-Signature-256 header against our webhook secret.

    Kept for parity with the original module. The consolidated app verifies webhook signatures in
    backend/security.py (`valid_signature`), which reads WEBHOOK_SECRET from settings.
    """
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    if not secret or not signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def parse_pr_id(pr_id: str) -> tuple[str, int]:
    """'owner/repo#12' -> ('owner/repo', 12)"""
    repo, number = pr_id.rsplit("#", 1)
    return repo, int(number)


def fetch_pr(repo: str, number: int, token: str | None = None) -> tuple[dict, list[dict]]:
    """Returns (pr info, changed files). Each file has filename, additions, deletions, patch."""
    until = deadline()
    with httpx.Client(headers=_headers(token), timeout=20) as c:
        pr = get(c, f"{API}/repos/{repo}/pulls/{number}", until)
        files: list[dict] = []
        for page in range(1, 31):  # GitHub lists at most 3000 files, 100 to a page
            r = get(c, f"{API}/repos/{repo}/pulls/{number}/files", until, {"per_page": 100, "page": page})
            batch = r.json()
            files += batch
            if len(batch) < 100:
                break
    return pr.json(), files


FAILED = {"failure", "timed_out", "startup_failure"}  # cancelled is left out: a newer push cancels runs, which is not a fault
PASSED = {"success", "neutral", "skipped"}


def ci_status(repo: str, sha: str, token: str | None = None) -> dict:
    """What the repository's CI says about one commit: GitHub Actions and other apps (check runs) plus
    older CI that reports commit statuses. Raises on API errors.

    state is "failure" when any finished check failed, "pending" when any is still running, "success"
    when every one passed, and "none" when nothing runs on the commit."""
    failed, pending, passed = [], [], 0
    until = deadline()
    with httpx.Client(headers=_headers(token), timeout=20) as c:
        runs = get(c, f"{API}/repos/{repo}/commits/{sha}/check-runs", until, {"per_page": 100})
        statuses = get(c, f"{API}/repos/{repo}/commits/{sha}/status", until)
    for run in runs.json().get("check_runs") or []:
        name = str(run.get("name") or "check")[:80]
        if run.get("status") != "completed":
            pending.append(name)
        elif run.get("conclusion") in FAILED:
            failed.append(name)
        elif run.get("conclusion") in PASSED:
            passed += 1
    for status in statuses.json().get("statuses") or []:
        name = str(status.get("context") or "status")[:80]
        if status.get("state") in ("failure", "error"):
            failed.append(name)
        elif status.get("state") == "pending":
            pending.append(name)
        elif status.get("state") == "success":
            passed += 1
    state = "failure" if failed else "pending" if pending else "success" if passed else "none"
    return {"state": state, "failed": failed[:5], "pending": pending[:5], "passed": passed}


FIX_RE = re.compile(r"\b(fix(es|ed)?|bug|hotfix|patch|regression|defect)\b", re.I)


def count_fix_commits(repo: str, path: str, months: int = 12, token: str | None = None) -> int:
    """Defect history from git itself: bug-fix commits on the default branch that touched this
    folder in the last N months (merge commits are ignored). Raises on API errors."""
    since = (datetime.now(timezone.utc) - timedelta(days=30 * months)).strftime("%Y-%m-%dT%H:%M:%SZ")
    firsts: list[str] = []
    until = deadline()
    with httpx.Client(headers=_headers(token), timeout=20) as c:
        for page in range(1, 11):  # up to 1000 commits; the defect points stop growing long before that
            r = get(c, f"{API}/repos/{repo}/commits", until, {"path": path, "since": since, "per_page": 100, "page": page})
            batch = r.json()
            firsts += [(x["commit"]["message"] or "").split("\n")[0] for x in batch]
            if len(batch) < 100:
                break
    return sum(1 for m in firsts if not m.startswith("Merge") and FIX_RE.search(m))


MODULE_RE = re.compile(r"[\w.-]+")


def count_defects(repo: str, module: str, token: str | None = None) -> int:
    """Open or closed issues labeled 'bug' that mention the module. Raises on API errors.

    The module name comes from folder names in the PR, which its author controls: a quote in it could close the
    phrase and add search qualifiers (another repo:, for example) and change the count, so only plain names pass."""
    if not MODULE_RE.fullmatch(module or ""):
        raise ValueError("module name is not a plain folder name, so it is not searched")
    q = f'repo:{repo} is:issue label:bug "{module}" in:title,body'
    until = deadline()
    with httpx.Client(headers=_headers(token), timeout=20) as c:
        r = get(c, f"{API}/search/issues", until, {"q": q, "per_page": 1})
        return r.json().get("total_count", 0)
