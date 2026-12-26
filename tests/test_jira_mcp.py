"""T-065 Jira MCP: the sign in to Atlassian's MCP server, and approved bugs filed with its createJiraIssue tool.
Only Atlassian's answers are faked (backend/jira_mcp._http); the app, its database and the filing code are real."""
import unittest
from json import dumps
from unittest import mock
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import jira_filing as jf
from backend import jira_mcp
from backend.accounts import hash_password
from backend.db import Base, JiraMcpLink, SessionLocal, User, engine, init_db
from backend.main import app
from backend.settings import settings

PASSWORD = "Mcp-Tester-2026"
ISSUE = jf.JiraIssue(project_key="VX", summary="Checkout answers 500", description="POST /checkout answered 500")


def approved():
    return type("Approval", (), {"gate": "ticket", "state": "approved"})()


class McpTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine)
        init_db()
        with SessionLocal() as db:
            user = User(email="qa@verixa.test", name="QA", password_hash=hash_password(PASSWORD),
                        atlassian_token="sealed", jira_cloud_id="cloud-1", jira_site="team.atlassian.net")
            db.add(user)
            db.commit()
            self.uid = user.id
        self.client = TestClient(app, base_url=settings.public_url, headers={"Origin": settings.public_url})
        self.assertEqual(self.client.post("/auth/login", json={"email": "qa@verixa.test", "password": PASSWORD}).status_code, 200)
        self.asked: list[tuple[str, dict]] = []
        self.refuse = False
        mock.patch.object(jira_mcp, "_http", side_effect=self.atlassian).start()
        self.rest = mock.patch.object(jf, "_post", return_value=httpx.Response(201, json={"key": "VX-7"})).start()
        self.addCleanup(mock.patch.stopall)

    def atlassian(self, method, url, headers=None, json=None, data=None):
        at = "https://auth.atlassian.com"
        if url == jira_mcp.ABOUT:
            return httpx.Response(200, json={"authorization_servers": [at + "/x"]})
        if url.endswith("/.well-known/oauth-authorization-server"):
            return httpx.Response(200, json={"registration_endpoint": at + "/reg", "token_endpoint": at + "/token",
                                             "authorization_endpoint": at + "/authorize"})
        if url.endswith("/reg"):
            return httpx.Response(201, json={"client_id": "c1"})
        if url.endswith("/token"):
            self.asked.append(("token", data))
            return httpx.Response(200, json={"access_token": "mcp-" + data["grant_type"], "refresh_token": "r2", "expires_in": 3600})
        self.asked.append((json["method"], {"auth": headers["Authorization"], **json.get("params", {})}))
        if json["method"] == "initialize":
            return httpx.Response(200, headers={"mcp-session-id": "s1"}, json={"id": 1, "result": {"protocolVersion": "2025-06-18"}})
        if json["method"] != "tools/call":
            return httpx.Response(202)
        self.assertEqual(headers["Mcp-Session-Id"], "s1")
        said = "no" if self.refuse else dumps({"data": {"key": "VX-42", "id": "1"}})
        body = dumps({"id": 2, "result": {"isError": self.refuse, "content": [{"type": "text", "text": said}]}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"event: message\ndata: {body}\n\n")

    def mcp_shown(self) -> bool:
        return self.client.get("/api/session").json()["atlassian"]["mcp"]

    def sign_in(self):
        self.assertFalse(self.mcp_shown())
        there = self.client.get("/api/jira/mcp/connect", follow_redirects=False)
        asked = parse_qs(urlparse(there.headers["location"]).query)
        self.assertEqual((asked["code_challenge_method"], asked["client_id"], asked["resource"]), (["S256"], ["c1"], [jira_mcp.SERVER]))
        back = self.client.get("/api/jira/mcp/callback", params={"code": "k", "state": asked["state"][0]}, follow_redirects=False)
        self.assertEqual(back.headers["location"], jira_mcp.DONE)
        self.assertTrue(self.mcp_shown())
        with SessionLocal() as db:
            self.assertNotIn("mcp-", db.get(JiraMcpLink, self.uid).data)  # encrypted

    def filer(self):
        with SessionLocal() as db, mock.patch("backend.integrations.atlassian_access_token", return_value="oauth-token"):
            return jf.filer_for(db, db.get(User, self.uid))

    def test_an_approved_bug_is_filed_through_mcp(self):
        self.sign_in()
        filed = jf.file_approved(approved(), ISSUE, self.filer())
        self.assertEqual((filed.key, filed.url, filed.filed_by), ("VX-42", "https://team.atlassian.net/browse/VX-42", "jira_mcp"))
        call = next(a for m, a in self.asked if m == "tools/call")
        self.assertEqual((call["name"], call["arguments"]["projectKey"], call["arguments"]["cloudId"]), ("createJiraIssue", "VX", "cloud-1"))
        self.assertEqual(self.rest.call_count, 0)  # Jira's REST API did not create it

    def test_without_the_link_or_on_a_refusal_the_rest_api_files_it(self):
        self.assertEqual(jf.file_approved(approved(), ISSUE, self.filer()).filed_by, "atlassian")
        self.sign_in()
        self.refuse = True
        self.assertEqual(jf.file_approved(approved(), ISSUE, self.filer()).filed_by, "atlassian")
        self.assertEqual(self.rest.call_count, 2)

    def test_a_bug_mcp_may_have_filed_is_not_filed_again(self):
        self.sign_in()

        def answer_with(result):
            def http(method, url, json=None, **kwargs):
                if (json or {}).get("method") != "tools/call":
                    return self.atlassian(method, url, json=json, **kwargs)
                if isinstance(result, Exception):
                    raise result
                return result
            return mock.patch.object(jira_mcp, "_http", side_effect=http)
        made = httpx.Response(200, json={"id": 2, "result": {"content": [{"type": "text", "text": "Created."}]}})
        for name, result in {"no answer": jira_mcp.NoAnswer(502, "did not answer"), "gateway": httpx.Response(504),
                             "cut off": httpx.Response(200, headers={"content-type": "text/event-stream"}, text=""),
                             "no key": made}.items():
            with self.subTest(name), answer_with(result), self.assertRaisesRegex(jf.JiraError, "check Jira before filing again"):
                jf.file_approved(approved(), ISSUE, self.filer())
        self.assertEqual(self.rest.call_count, 0)
        with answer_with(HTTPException(502, "Could not reach")):  # never sent, so the REST API may file it
            self.assertEqual(jf.file_approved(approved(), ISSUE, self.filer()).filed_by, "atlassian")
    def test_nothing_is_filed_without_gate_3(self):
        self.sign_in()
        with self.assertRaises(PermissionError):
            jf.file_approved(None, ISSUE, self.filer())
        self.assertFalse(any(m == "tools/call" for m, _ in self.asked))

    def test_an_expired_sign_in_is_renewed_and_kept(self):
        self.sign_in()
        with SessionLocal() as db:
            jira_mcp._save(db, self.uid, {**jira_mcp._load(db, self.uid), "until": 0})
        self.assertEqual(jira_mcp._token(self.uid), "mcp-refresh_token")
        with SessionLocal() as db:
            self.assertEqual(jira_mcp._load(db, self.uid)["refresh"], "r2")

    def test_a_wrong_state_links_nothing(self):
        self.client.get("/api/jira/mcp/connect", follow_redirects=False)
        back = self.client.get("/api/jira/mcp/callback", params={"code": "k", "state": "other"}, follow_redirects=False)
        self.assertEqual(back.headers["location"], jira_mcp.FAILED)
        self.assertFalse(self.mcp_shown())

    def test_disconnecting_forgets_it(self):
        self.sign_in()
        self.assertEqual(self.client.post("/api/jira/mcp/disconnect").status_code, 204)
        self.assertFalse(self.mcp_shown())

    def test_signed_out_cannot_connect(self):
        self.client.post("/auth/logout")
        self.assertEqual(self.client.get("/api/jira/mcp/connect", follow_redirects=False).status_code, 401)


class McpAddressTests(unittest.TestCase):
    def test_only_atlassian_is_ever_called(self):
        for url in ("http://mcp.atlassian.com/x", "https://evil.example/x", "https://atlassian.com.evil.example/x"):
            with self.assertRaises(HTTPException):
                jira_mcp._http("GET", url)

    def test_a_request_that_was_sent_is_told_apart_from_one_that_was_not(self):
        for error, sent in ((httpx.ReadTimeout("x"), True), (httpx.RemoteProtocolError("x"), True), (httpx.ConnectError("x"), False)):
            with mock.patch.object(jira_mcp.httpx, "request", side_effect=error), self.assertRaises(HTTPException) as caught:
                jira_mcp._http("POST", jira_mcp.SERVER)
            self.assertEqual(isinstance(caught.exception, jira_mcp.NoAnswer), sent, error)


if __name__ == "__main__":
    unittest.main()
