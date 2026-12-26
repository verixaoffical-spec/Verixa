"""Hardening item 6: a workspace may start only so many costly jobs in an hour, whoever in it presses the button."""
from unittest import mock

from backend import access, test_service
from backend.agent_db import Approval
from backend.db import Membership, SessionLocal, User

from .test_analysis_integration import payload
from .test_crud import count, row
from .test_run_now import RunNowCase


class LimitTests(RunNowCase):
    def setUp(self):
        super().setUp()
        for limit in (access.ai_work, access.test_runs):
            limit._fails.clear()
            mock.patch.object(limit, "limit", 2).start()

    def tearDown(self):
        access.ai_work._fails.clear()
        access.test_runs._fails.clear()
        super().tearDown()

    def run_once(self, client=None):
        test_service.RUNNING.clear()  # as if the run before had ended
        return self.press(client=client)

    def test_run_now_stops_at_the_limit_for_the_whole_workspace(self):
        self.assertEqual(self.press().status_code, 409)  # an empty Test Library: refused requests are not counted
        self.upload()
        member = self.new_client()
        self.signup("mem@example.com", client=member)
        with SessionLocal() as db:
            db.add(Membership(user_id=row(User, email="mem@example.com").id, workspace_id=self.uid, role="member"))
            db.commit()
        self.assertEqual([self.run_once().status_code, self.run_once(member).status_code], [202, 202])
        for client in (self.client, member):
            res = self.run_once(client)
            self.assertEqual(res.status_code, 429, res.text)
            self.assertIn("2 test runs in the last hour", res.json()["detail"])
            self.assertTrue(0 < int(res.headers["Retry-After"]) <= 3600)
        self.assertEqual(count(Approval), 2)
        self.assertNotIn((self.project_id, 4), test_service.RUNNING)  # a refused press does not block the next one

    def test_analyses_and_drafts_share_one_limit_and_other_workspaces_keep_theirs(self):
        with self.fake_manager():
            self.assertEqual(self.client.post("/api/analysis/analyse", json={"pr_number": 4}).status_code, 200)
        with mock.patch("backend.draft_service.draft_pr", side_effect=ValueError("counted all the same")), self.assertRaises(ValueError):
            self.client.post("/api/drafts", json={"pr_number": 4})
        for path in ("/api/analysis/analyse", "/api/drafts"):
            self.assertEqual(self.client.post(path, json={"pr_number": 4}).status_code, 429, path)
        bob = self.new_client()
        self.connected_user("bob@example.com", repo="bob/shop", client=bob)
        with self.fake_manager():
            self.assertNotEqual(bob.post("/api/analysis/analyse", json={"pr_number": 4}).status_code, 429)
        with self.fake_manager():  # GitHub's own deliveries are never refused
            self.assertEqual(self.deliver(payload()).status_code, 202)


del RunNowCase