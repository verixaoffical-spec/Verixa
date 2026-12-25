"""The flows a customer cannot do without, each from the first request to the last, through the real app:

    sign up and log in | connect GitHub and Jira | score a pull request | Run Now | bug draft to Jira

Real here: the app, its database (SQLite, or PostgreSQL through TEST_DATABASE_URL), sessions, webhook signatures, the
background jobs, Newman and Playwright, and a running shop to test. Faked: GitHub, Atlassian and email, and those two at
the network, so the addresses, tokens and JSON that Verixa sends are checked too. Any other outside address fails.

scripts/verify/break_flows.py breaks each flow on purpose and expects this file to notice.
The browser test needs Chromium and runs with FLOW_BROWSER=1 (CI sets it). There is no billing in Verixa to test.
"""
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.parse as up
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from backend import test_service
from backend.agent_db import Approval, EvidenceRow, RiskAssessment, TestResultRow, TestRun, Ticket
from backend.db import Project, SessionLocal, User
from backend.main import app
from backend.security import unseal
from backend.settings import settings

from .test_analysis_integration import EXPECTED, PR_FILES, PR_INFO, payload
from .test_crud import PASSWORD, CrudTestCase, count, row

ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / "staging" / "tests"
REPO, SHA = "ada/shop", PR_INFO["head"]["sha"]
LOCAL = {"localhost", "127.0.0.1"}


class Outside:
    """GitHub and Atlassian as Verixa sees them on the wire. Remembers every request."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.unexpected: list[str] = []
        self.hooks: list[dict] = []
        self.issues: list[dict] = []
        self.jira_down = False

    def sent(self, method: str, path: str) -> list[dict]:
        return [body for m, p, body in self.calls if (m, p) == (method, path)]

    def answer(self, request: httpx.Request) -> httpx.Response:
        raw = request.read()
        form = "form-urlencoded" in request.headers.get("content-type", "")
        body = dict(up.parse_qsl(raw.decode())) if form else json.loads(raw or b"{}")
        method, host, path = request.method, request.url.host, request.url.path
        self.calls.append((method, host + path, body))
        token = request.headers.get("authorization", "")
        if (method, host + path) == ("POST", "github.com/login/oauth/access_token"):
            good = body.get("code") == "gh-code" and body.get("client_secret") == settings.github_client_secret
            return httpx.Response(200, json={"access_token": "gh-token"} if good else {"error": "bad_verification_code"})
        if (method, host + path) == ("POST", "auth.atlassian.com/oauth/token"):
            if body.get("code") != "atl-code":
                return httpx.Response(403, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "atl-token", "refresh_token": "atl-refresh", "expires_in": 3600})
        if host == "api.github.com":
            return self.github(method, path, body) if token == "Bearer gh-token" else httpx.Response(401, json={})
        if host == "api.atlassian.com":
            return self.atlassian(method, path, body) if token == "Bearer atl-token" else httpx.Response(401, json={})
        self.unexpected.append(f"{method} {host}{path}")
        raise httpx.ConnectError("not a service this test knows", request=request)

    def github(self, method: str, path: str, body: dict) -> httpx.Response:
        base = f"/repos/{REPO}"
        if path == "/user":
            return httpx.Response(200, json={"id": 77, "login": "ada", "name": "Ada Lovelace"})
        if path == "/user/repos":
            return httpx.Response(200, json=[{"full_name": REPO, "permissions": {"admin": True}},
                                             {"full_name": "other/readonly", "permissions": {"admin": False}}])
        if path == f"{base}/hooks":
            if method == "POST":
                self.hooks.append({"id": 501, **body})
                return httpx.Response(201, json=self.hooks[-1])
            return httpx.Response(200, json=self.hooks)
        if path == f"{base}/hooks/501/pings":  # GitHub answers this and delivers a ping, signed with the hook's secret
            deliver(TestClient(app), {"zen": "Keep it logically awesome.", "repository": {"full_name": REPO}}, "ping",
                    secret=self.hooks[0]["config"]["secret"])
            return httpx.Response(204)
        if path == f"{base}/pulls/4":
            return httpx.Response(200, json=PR_INFO)
        if path == f"{base}/pulls/4/files":
            return httpx.Response(200, json=PR_FILES)
        if path in (f"{base}/pulls", f"{base}/commits"):
            return httpx.Response(200, json=[])
        if path == "/search/issues":
            return httpx.Response(200, json={"total_count": 0})
        return httpx.Response(404, json={"message": "Not Found"})

    def atlassian(self, method: str, path: str, body: dict) -> httpx.Response:
        if path == "/oauth/token/accessible-resources":  # name is not the address: that is what Atlassian answers
            return httpx.Response(200, json=[{"id": "cloud-1", "name": "Ada Team", "url": "https://ada-team.atlassian.net"}])
        if path == "/ex/jira/cloud-1/rest/api/3/project/search":
            return httpx.Response(200, json={"values": [{"key": "QA", "name": "QA Board"}]})
        if (method, path) == ("POST", "/ex/jira/cloud-1/rest/api/3/issue"):
            if self.jira_down:
                return httpx.Response(503, json={"errorMessages": ["down"]})
            self.issues.append(body["fields"])
            return httpx.Response(201, json={"id": "1", "key": f"QA-{len(self.issues)}"})
        return httpx.Response(404, json={})


def deliver(client, body: dict, event: str, secret: str | None = None):
    raw = json.dumps(body).encode()
    signature = hmac.new((secret or settings.webhook_secret).encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/webhooks/github", content=raw, headers={
        "x-github-event": event, "x-github-delivery": f"d-{event}", "content-type": "application/json",
        "x-hub-signature-256": f"sha256={signature}"})


class FlowCase(CrudTestCase):
    def setUp(self):
        super().setUp()
        for fake in self.github.values():  # this file fakes the network instead of Verixa's own functions
            fake.stop()
        from agents.analysis import _CACHE, ANALYSES
        for memory in (ANALYSES, _CACHE, test_service.RUNNING, test_service.STEPS):
            memory.clear()
        self.outside = Outside()
        real = httpx.HTTPTransport.handle_request

        def handle(transport, request):
            return real(transport, request) if request.url.host in LOCAL else self.outside.answer(request)
        mock.patch.object(httpx.HTTPTransport, "handle_request", handle).start()
        mock.patch("backend.jira_filing.RETRY_PAUSE", 0).start()

    def tearDown(self):
        self.assertEqual(self.outside.unexpected, [], "Verixa called a service nobody expected")
        with SessionLocal() as db:  # other test files count these rows
            for model in (Ticket, EvidenceRow, TestResultRow, TestRun, Approval):
                db.query(model).delete()
            db.commit()
        super().tearDown()

    # ---- the steps a person takes ----

    def link(self, provider: str, code: str, state: str | None = None):
        """Verixa sends the person to the provider; they press Allow and come back with a code."""
        res = self.client.get("/auth/start")
        there = up.urlsplit(res.headers["location"])
        query = dict(up.parse_qsl(there.query))
        self.assertEqual(query["redirect_uri"], f"{settings.public_url}/auth/{provider}/callback")
        return there.netloc, self.client.get(f"/auth/{provider}/callback?" + up.urlencode(
            {"code": code, "state": state or query["state"]}))

    def connect(self):
        self.assertEqual(self.signup().status_code, 200)
        self.assertEqual(self.link("github", "gh-code")[0], "github.com")
        self.assertEqual(self.link("atlassian", "atl-code")[0], "auth.atlassian.com")
        res = self.client.post("/api/connect", json={"repo": REPO, "project_key": "QA"})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def score(self):
        self.connect()
        self.assertEqual(deliver(self.client, payload(), "pull_request").status_code, 202)

    def shop(self, bugs="checkout_500") -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--app-dir", str(ROOT / "staging" / "shop"),
                                 "--port", str(port)], env={**os.environ, "SHOP_BUGS": bugs, "SHOP_COMMIT": SHA},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        for _ in range(120):
            try:
                httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.25)
        mock.patch.object(settings, "staging_base_url", f"http://localhost:{port}").start()

    def run_now(self, **library) -> dict:
        """Uploads tests, presses Run Now and waits, as the dashboard does, until the run has ended."""
        self.assertEqual(self.apply(**library).status_code, 200)
        res = self.client.post("/api/runs", json={"pr_number": 4})
        self.assertEqual(res.status_code, 202, res.text)
        for _ in range(480):
            run = self.client.get("/api/runs?pr_number=4").json()["items"][0]
            if run["state"] != "running":
                return run
            time.sleep(0.25)
        self.fail("the run did not end in two minutes")

    def api_tests(self) -> dict:
        name = "demo-shop.postman_collection.json"
        return {"collection": {"name": name, "text": (STAGING / "postman" / name).read_text(encoding="utf-8")}}

    def tickets(self) -> list[dict]:
        return self.client.get("/api/tickets?pr_number=4").json()["items"]


class SignUpAndLogInFlow(FlowCase):
    def test_sign_up_confirm_log_out_and_log_in(self):
        self.assertEqual(self.start_signup().status_code, 202)
        login = {"email": "ada@example.com", "password": PASSWORD}
        self.assertEqual(self.client.post("/auth/login", json=login).status_code, 401)  # the email is not confirmed yet
        token = self.token_for("ada@example.com")
        self.assertEqual(self.client.post("/auth/verify-email", json={"token": token}).status_code, 200)
        self.assertEqual(self.session()["account"]["email"], "ada@example.com")

        self.assertEqual(self.client.post("/auth/logout").status_code, 204)
        self.assertEqual(self.client.get("/api/analysis/pull-requests").status_code, 401)
        self.assertEqual(self.client.post("/auth/login", json={**login, "password": "not the password 1"}).status_code, 401)
        self.assertEqual(self.client.post("/auth/login", json=login).status_code, 200)
        self.assertEqual(self.client.get("/api/analysis/pull-requests").status_code, 200)


class ConnectFlow(FlowCase):
    def test_linking_both_accounts_and_connecting_a_repository(self):
        self.assertTrue(self.connect()["delivered"])
        user = row(User, email="ada@example.com")
        self.assertEqual((user.github_login, user.jira_cloud_id, user.jira_site), ("ada", "cloud-1", "ada-team.atlassian.net"))
        for stored, plain in ((user.github_token, "gh-token"), (user.atlassian_token, "atl-token")):
            self.assertNotIn(plain, stored)
            self.assertEqual(unseal(stored), plain)
        hook = self.outside.hooks[0]
        self.assertEqual((hook["config"]["url"], hook["config"]["secret"], hook["events"]),
                         (f"{settings.public_url}/webhooks/github", settings.webhook_secret, ["pull_request", "check_suite"]))
        project = row(Project, repo=REPO)
        self.assertEqual((project.jira_key, project.hook_id), ("QA", 501))
        self.assertIsNotNone(project.webhook_verified_at)

    def test_a_callback_this_browser_did_not_start_links_nothing(self):
        self.signup()
        self.assertIn("error=", self.link("github", "gh-code", state="someone-elses")[1].headers["location"])
        self.assertIsNone(row(User, email="ada@example.com").github_token)
        self.assertEqual(self.outside.calls, [])


class PullRequestScoringFlow(FlowCase):
    def test_a_pull_request_on_github_becomes_a_risk_label_on_the_dashboard(self):
        self.score()
        prs = self.client.get("/api/analysis/pull-requests").json()["items"]
        self.assertEqual(len(prs), 1, "the pull request was not scored")
        pr = prs[0]
        self.assertEqual((pr["pr_number"], pr["risk_label"], pr["score"]), (4, "High", EXPECTED["score"]))
        self.assertEqual(count(Approval), 0)  # scoring never starts a test

    def test_a_delivery_github_did_not_sign_is_not_scored(self):
        self.connect()
        self.assertEqual(deliver(self.client, payload(), "pull_request", secret="a guess").status_code, 401)
        self.assertEqual(count(RiskAssessment), 0)


class RunNowAndJiraFlow(FlowCase):
    def test_run_now_finds_the_bug_and_the_approved_ticket_reaches_jira(self):
        self.score()
        self.shop()
        run = self.run_now(**self.api_tests())
        self.assertEqual((run["state"], run["counts"]["passed"], run["counts"]["failed"]), ("results_ready", 7, 1), run)
        press = row(Approval, gate="run")
        self.assertEqual((press.approved_by, press.head_sha), (row(User, email="ada@example.com").id, SHA))
        bugs = [r for r in run["runs"][0]["results"] if r["classification"] == "real_bug"]
        self.assertEqual(len(bugs), 1)
        self.assertIn("Check out", bugs[0]["title"])

        drafts = self.tickets()
        self.assertEqual([t["state"] for t in drafts], ["draft"])  # one for the one bug
        self.assertEqual(self.outside.issues, [])                 # and nothing in Jira yet
        draft = drafts[0]

        self.outside.jira_down = True  # the approval survives Jira being down, and filing again needs no second one
        self.assertEqual(self.client.post(f"/api/tickets/{draft['id']}/approve", json={}).json()["state"], "approved")
        self.outside.jira_down = False
        filed = self.client.post(f"/api/tickets/{draft['id']}/file").json()
        self.assertEqual((filed["state"], filed["jira_key"], filed["jira_url"]),
                         ("filed", "QA-1", "https://ada-team.atlassian.net/browse/QA-1"))
        issue, = self.outside.issues
        self.assertEqual((issue["project"]["key"], issue["summary"]), ("QA", draft["title"]))
        self.assertIn("500", json.dumps(issue["description"]))
        self.assertEqual(count(Approval, gate="ticket"), 1)

    @unittest.skipUnless(os.environ.get("FLOW_BROWSER") == "1", "needs Chromium: set FLOW_BROWSER=1")
    def test_run_now_drives_a_real_browser(self):
        self.score()
        self.shop()
        name = "checkout.spec.ts"
        run = self.run_now(specs=[{"name": name, "text": (STAGING / "playwright" / name).read_text(encoding="utf-8")}])
        self.assertEqual((run["state"], run["counts"]["passed"], run["counts"]["failed"]), ("results_ready", 3, 1), run)
        self.assertEqual([r["title"] for r in run["runs"][0]["results"] if r["classification"] == "real_bug"],
                         ["checkout places an order and empties the cart"])
        self.assertEqual([t["state"] for t in self.tickets()], ["draft"])


if __name__ == "__main__":
    unittest.main()
