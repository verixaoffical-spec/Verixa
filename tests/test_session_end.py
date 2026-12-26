"""Hardening item 7: a session ends 14 days after signing in, also when it is used every day."""
import time
from unittest import mock

from backend import auth, live
from backend.db import SessionLocal, User

from .test_crud import CrudTestCase


class SessionEndTests(CrudTestCase):
    def test_a_session_in_daily_use_still_ends(self):
        uid = self.connected_user(repo="ada/shop")
        start, day = time.time(), 24 * 60 * 60
        for days in (1, 7, 13.9):  # each answer renews the cookie, not the moment of signing in
            with mock.patch.object(auth.time, "time", return_value=start + days * day):
                self.assertEqual(self.client.get("/api/analysis/pull-requests").status_code, 200, days)
        with mock.patch.object(auth.time, "time", return_value=start + 14.1 * day):
            self.assertEqual(self.client.get("/api/analysis/pull-requests").status_code, 401)
            with SessionLocal() as db:
                version = db.get(User, uid).session_version
            self.assertIsNone(live._watched_repo({"uid": uid, "ver": version, "auth_at": start}))
            self.assertEqual(live._watched_repo({"uid": uid, "ver": version, "auth_at": start + 14 * day}), "ada/shop")

    def test_a_cookie_without_the_moment_of_signing_in_is_over(self):
        self.assertTrue(auth.session_over({"uid": 1, "ver": 0}, User(session_version=0)))


del CrudTestCase