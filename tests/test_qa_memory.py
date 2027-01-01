"""T-100 QA Memory: decisions on tickets are remembered without secrets, a new draft shows the earlier decisions most
like it, the Analysis Agent can count a module's confirmed bugs, and a memory failure never blocks a decision."""
import asyncio
import json
from unittest import mock

from backend import memory, ticket_service
from backend.agent_db import MemoryEntry, Ticket
from backend.db import SessionLocal

from .test_crud import count, row
from .test_gate_three import GateThreeCase
from .test_tickets import KEY


class VectorTests(GateThreeCase):
    def test_alike_bugs_score_higher_than_unrelated_ones(self):
        a = memory._local_vector("cart total is wrong after adding the first item")
        b = memory._local_vector("cart total wrong when the first item is added")
        c = memory._local_vector("login page shows a blank screen on safari")
        self.assertGreater(memory.cosine(a, b), memory.cosine(a, c))
        self.assertEqual(len(a), memory.DIM)


class MemoryFlowTests(GateThreeCase):
    def test_approving_remembers_a_real_bug_without_secrets_and_still_files(self):
        res = self.approve(summary=f"Cart misses the first item {KEY}")
        self.assertEqual((res.status_code, res.json()["state"]), (200, "filed"), res.text)
        e = row(MemoryEntry, kind="real_bug")
        self.assertEqual((e.pr_number, e.decision, e.user_id), (4, "approved", self.uid))
        self.assertNotIn(KEY, e.text)
        self.assertEqual(len(json.loads(e.embedding)), memory.DIM)

    def test_rejecting_remembers_not_a_bug_with_the_reason(self):
        res = self.client.post(f"/api/tickets/{self.ticket.id}/reject", json={"note": "staging was being redeployed"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn("staging was being redeployed", row(MemoryEntry, kind="not_a_bug").text)

    def test_a_new_draft_shows_the_earlier_decision_like_it(self):
        self.assertEqual(json.loads(row(Ticket, id=self.ticket.id).draft)["seen_before"], [])
        self.approve()
        again = asyncio.run(ticket_service.draft_run(self.save_run("a1-ui-2"), use_model=False))[0]
        seen = json.loads(row(Ticket, id=again.id).draft)["seen_before"]
        self.assertEqual((seen[0]["kind"], seen[0]["pr_number"]), ("real_bug", 4))
        self.assertGreater(seen[0]["similarity"], 0.9)

    def test_a_memory_failure_never_blocks_the_decision(self):
        with mock.patch("backend.memory.embed", side_effect=RuntimeError("down")):
            res = self.approve()
        self.assertEqual((res.status_code, res.json()["state"]), (200, "filed"))
        self.assertEqual(count(MemoryEntry), 0)

    def test_confirmed_bugs_of_a_module_are_counted_for_the_analysis(self):
        with SessionLocal() as db:
            for kind in ("real_bug", "real_bug", "not_a_bug"):
                memory.remember(db, self.project_id, self.ticket.repo, kind, "checkout breaks", module="checkout")
            db.commit()
        self.assertEqual(memory.real_bugs_in_module(self.ticket.repo, "checkout"), 2)
        self.assertEqual(memory.real_bugs_in_module(self.ticket.repo, "login"), 0)


class MemoryPageTests(GateThreeCase):
    def test_the_page_lists_searches_and_filters_the_projects_memory(self):
        self.approve()
        page = self.client.get("/api/memory").json()
        self.assertEqual((page["total"], page["items"][0]["kind"]), (1, "real_bug"))
        found = self.client.get("/api/memory", params={"q": self.ticket.title}).json()["items"]
        self.assertGreater(found[0]["similarity"], 0.9)
        self.assertEqual(self.client.get("/api/memory", params={"kind": "not_a_bug"}).json()["items"], [])
        self.assertEqual(self.client.get("/api/memory", params={"kind": "anything"}).status_code, 422)
