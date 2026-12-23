"""T-056: many people at once. Requests, analyses and test runs past the limit wait their turn; none is lost."""
import asyncio
import unittest
from unittest import mock

import httpx
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend import analysis_service, capacity, db, test_service
from backend.accounts import Throttle
from backend.settings import settings


class RequestSlotTests(unittest.TestCase):
    def ask(self, app: FastAPI, path: str, times: int) -> list[httpx.Response]:
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=30) as c:
                return await asyncio.gather(*(c.get(path) for _ in range(times)))
        return asyncio.run(go())

    def app(self) -> FastAPI:
        app = FastAPI()
        app.state.open = app.state.most = 0

        def first_query(session: Session = Depends(db.get_db)) -> Session:  # like current_user: takes the connection early
            session.execute(text("SELECT 1"))
            app.state.open += 1
            app.state.most = max(app.state.most, app.state.open)
            return session

        @app.get("/quick")
        def quick(session: Session = Depends(first_query)):
            session.execute(text("SELECT 1"))
            app.state.open -= 1
            return "ok"

        @app.get("/slow")
        async def slow(session: Session = Depends(first_query)):
            session.commit()
            db.step_aside(session)
            await asyncio.sleep(1)
            session.execute(text("SELECT 1"))  # still usable afterwards
            return "ok"
        return app

    def test_five_times_more_requests_than_connections_all_get_an_answer(self):
        app = self.app()
        with mock.patch.object(db, "request_slots", capacity.Slots(4)):
            answers = self.ask(app, "/quick", settings.db_connections * 5)
        self.assertEqual({r.status_code for r in answers}, {200})
        self.assertLessEqual(app.state.most, 4)  # never more connections than slots
        self.assertEqual(db.engine.pool.checkedout(), 0)  # type: ignore[attr-defined]

    def test_a_request_waiting_for_github_keeps_no_slot(self):
        with mock.patch.object(db, "request_slots", capacity.Slots(1)):
            start = asyncio.new_event_loop().time()
            answers = self.ask(self.app(), "/slow", 5)
            took = asyncio.new_event_loop().time() - start
        self.assertEqual({r.status_code for r in answers}, {200})
        self.assertLess(took, 4)  # one after the other would be 5 seconds

    def test_no_slot_in_time_is_a_clear_503_and_not_a_hang(self):
        slots = capacity.Slots(1)
        with mock.patch.object(db, "request_slots", slots), mock.patch.object(slots, "take", mock.AsyncMock(return_value=False)):
            answer, = self.ask(self.app(), "/quick", 1)
        self.assertEqual(answer.status_code, 503)
        self.assertEqual(answer.headers["retry-after"], "5")


class SlotTests(unittest.IsolatedAsyncioTestCase):
    async def test_take_gives_up_after_its_time_and_leaves_the_count_right(self):
        slots = capacity.Slots(1)
        self.assertTrue(await slots.take())
        self.assertFalse(await slots.take(timeout=0.05))
        slots.give_back()
        self.assertTrue(await slots.take(timeout=0.05))
        self.assertTrue(slots.full())

    async def test_analyses_and_test_runs_go_a_few_at_a_time(self):
        now = most = 0

        async def work(*_):
            nonlocal now, most
            now += 1
            most = max(most, now)
            await asyncio.sleep(0.02)
            now -= 1
            return {}

        with mock.patch.object(analysis_service, "load_runner", mock.AsyncMock(return_value=work)), \
                mock.patch.object(analysis_service, "store_result"), mock.patch.object(analysis_service, "SessionLocal"), \
                mock.patch.object(test_service, "set_state", mock.AsyncMock()):
            await asyncio.gather(*(analysis_service._score_one(i, f"a/b#{i}", None) for i in range(12)))
        self.assertEqual(most, settings.analyses_at_once)

        most = 0
        with mock.patch.object(test_service, "execute", work), mock.patch.dict(test_service.STEPS, clear=True):
            for i in range(6):
                test_service.start(i, 1, "a/b", i, "f" * 40, 1, "http://localhost")
            await asyncio.gather(*test_service._TASKS)
            waited = [i for i, steps in test_service.STEPS.items() if "starts by itself" in steps[0]["text"]]
        self.assertEqual(most, settings.test_runs_at_once)
        self.assertEqual(len(waited), 6 - settings.test_runs_at_once)  # and the person who waits is told why


class ThrottleMemoryTests(unittest.TestCase):
    def test_old_keys_are_dropped_and_blocked_ones_stay(self):
        t = Throttle(limit=1, window=60)
        with mock.patch.object(Throttle, "KEYS_MAX", 50):
            for i in range(50):
                t.fail(f"old{i}", at=0)
            t.fail("blocked", at=100)
        self.assertEqual(set(t._fails), {"blocked"})
        self.assertGreater(t.retry_after("blocked", at=101), 0)


if __name__ == "__main__":
    unittest.main()
