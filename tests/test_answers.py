"""T-056: kept answers. The same screen twice costs a few small queries, and nobody ever sees old or someone else's data."""
import base64
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from backend import analysis_api, answers
from backend.agent_db import AgentBase, PrFileSnapshot, RiskAssessment, init_agent_db
from backend.db import Base, Project, SessionLocal, User, engine, init_db
from backend.main import app
from backend.settings import settings

FEED, OVERVIEW = "/api/analysis/pull-requests", "/api/analysis/overview?days=30"


class KeptAnswers(unittest.TestCase):
    def setUp(self):
        AgentBase.metadata.drop_all(engine)
        Base.metadata.drop_all(engine)
        init_db()
        init_agent_db()
        answers.forget()
        with SessionLocal() as db:
            for who in ("ada", "bob"):
                user = User(email=f"{who}@example.com")
                db.add(user)
                db.flush()
                project = Project(user_id=user.id, repo="team/shop", jira_key="QA", jira_name="QA")  # the same repository
                db.add(project)
                db.flush()
                db.add(self.row(project.id, 1, title=f"{who}'s change"))
            db.commit()

    def tearDown(self):
        AgentBase.metadata.drop_all(engine)
        Base.metadata.drop_all(engine)

    def row(self, project_id: int, number: int, **extra) -> RiskAssessment:
        return RiskAssessment(project_id=project_id, repo="team/shop", pr_number=number, head_sha=f"{number:040x}", state="scored",
                              risk_label="Low", score=1, author="ada", created_at=datetime.now(timezone.utc) - timedelta(hours=1), **extra)

    def get(self, uid: int, path: str) -> dict:
        cookie = TimestampSigner(str(settings.secret_key)).sign(base64.b64encode(json.dumps({"uid": uid, "ver": 0, "auth_at": int(time.time())}).encode())).decode()
        res = TestClient(app, cookies={"session": cookie}).get(path)
        self.assertEqual((res.status_code, res.headers["cache-control"]), (200, "no-store"))  # browsers still keep nothing
        return res.json()

    def test_the_second_look_is_not_worked_out_again_and_is_the_same(self):
        with mock.patch.object(analysis_api, "_feed", wraps=analysis_api._feed) as feed, \
                mock.patch.object(analysis_api, "_analytics", wraps=analysis_api._analytics) as analytics:
            self.assertEqual(self.get(1, FEED), self.get(1, FEED))
            self.assertEqual(self.get(1, OVERVIEW), self.get(1, OVERVIEW))
            self.get(1, "/api/analysis/overview?days=7")  # another period is another answer
        self.assertEqual((feed.call_count, analytics.call_count), (1, 2))

    def test_every_change_shows_at_once(self):
        self.assertEqual(self.get(1, FEED)["counts"]["Low"], 1)
        with SessionLocal() as db:  # changed
            db.get(RiskAssessment, 1).risk_label = "High"
            db.commit()
        self.assertEqual(self.get(1, FEED)["counts"]["High"], 1)
        with SessionLocal() as db:  # added
            db.add(self.row(1, 2))
            db.commit()
        self.assertEqual(self.get(1, FEED)["counts"]["total"], 2)
        self.assertEqual(self.get(1, OVERVIEW)["files"], [])
        with SessionLocal() as db:  # the list of files read for an analysis
            db.add(PrFileSnapshot(assessment_id=1, head_sha="1", data=json.dumps({"files": [{"path": "a.py", "risk": "High"}]})))
            db.commit()
        self.assertEqual(self.get(1, OVERVIEW)["files"][0]["name"], "a.py")
        with SessionLocal() as db:  # removed
            db.delete(db.get(RiskAssessment, 3))
            db.commit()
        self.assertEqual(self.get(1, FEED)["counts"]["total"], 1)
        with SessionLocal() as db:  # another repository connected
            db.get(Project, 1).repo = "team/other"
            db.commit()
        self.assertEqual((self.get(1, FEED)["project"]["repo"], self.get(1, FEED)["items"]), ("team/other", []))

    def test_two_accounts_on_one_repository_never_share_an_answer(self):
        self.assertEqual(self.get(1, FEED)["items"][0]["title"], "ada's change")
        self.assertEqual(self.get(2, FEED)["items"][0]["title"], "bob's change")
        self.assertEqual(TestClient(app).get(FEED).status_code, 401)  # and nobody signed out gets one

    def test_answers_grow_old_and_the_memory_is_bounded(self):
        build = mock.Mock(return_value={"a": 1})
        with mock.patch.object(answers.time, "monotonic", side_effect=[0, 59, 61, 61]):
            for _ in range(3):
                answers.answer("k", 1, build)
        self.assertEqual(build.call_count, 2)
        with mock.patch.object(answers, "KEEP", 5), mock.patch.object(answers, "LARGEST", 100):
            for i in range(20):
                answers.answer(i, 1, build)
            answers.answer("large", 1, lambda: {"a": "x" * 200})
        self.assertEqual(list(answers._kept), [15, 16, 17, 18, 19])


if __name__ == "__main__":
    unittest.main()
