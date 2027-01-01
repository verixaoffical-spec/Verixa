"""T-110 Suggest a Fix: the agent's answer is checked in code and retried with feedback; a fix is saved on the draft
only, never applied, filed in Jira only with an approved ticket, and can be removed; a failure leaves the draft as it was."""
import asyncio
import json
from unittest import mock

from agents import fix

from .test_crud import row
from .test_gate_three import GateThreeCase
from backend.agent_db import Ticket

FILES = [{"filename": "shop/cart.py", "patch": "@@ -1 +1 @@\n-total = sum(items[1:])\n+total = sum(items)"}]
GOOD = {"diff": "--- a/shop/cart.py\n+++ b/shop/cart.py\n@@ -1 +1 @@\n-total = sum(items[1:])\n+total = sum(items)",
        "explanation": "The total skipped the first item of the cart. Summing every item makes it match the expected price."}


def answers(*replies):
    it = iter(replies)
    return mock.patch("agents.fix.ask", side_effect=lambda *a, **k: (next(it), "groq/test"))  # patch makes an AsyncMock


class CheckTests(GateThreeCase):
    def test_a_good_answer_passes(self):
        self.assertEqual(fix.check(GOOD, ["shop/cart.py"]), [])

    def test_bad_answers_say_what_is_wrong(self):
        self.assertTrue(fix.check("nope", ["shop/cart.py"]))
        self.assertIn("headers", fix.check({**GOOD, "diff": "change the total please"}, ["shop/cart.py"])[0])
        self.assertIn("files in this pull request", fix.check(GOOD, ["shop/login.py"])[0])
        self.assertIn("keys", fix.check({**GOOD, "diff": GOOD["diff"] + "\n+KEY = 'ghp_" + "a" * 36 + "'"}, ["shop/cart.py"])[0])

    def test_a_rejected_answer_is_asked_again_with_the_problem(self):
        with answers({"diff": "x" * 20, "explanation": "short"}, GOOD) as ask:
            got, problems = asyncio.run(fix.suggest("cart total", "Expected $57", FILES, []))
        self.assertEqual((got["diff"], problems), (GOOD["diff"], []))
        self.assertIn("rejected", ask.call_args_list[1].args[2])


class FixFlowTests(GateThreeCase):
    def setUp(self):
        super().setUp()
        with __import__("backend.db", fromlist=["SessionLocal"]).SessionLocal() as db:
            db.get(Ticket, self.ticket.id).pr_number = 4
            db.commit()
        mock.patch("backend.tickets_api.github_access_token", return_value="tok").start()
        mock.patch("backend.tickets_api.github_user", return_value=None).start()
        mock.patch("agents.github_client.fetch_pr", return_value=({}, FILES)).start()

    def test_a_fix_is_saved_on_the_draft_then_filed_with_the_approved_ticket(self):
        with answers(GOOD):
            res = self.client.post(f"/api/tickets/{self.ticket.id}/fix", json={})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["draft"]["fix"]["diff"], GOOD["diff"])
        self.assertEqual(self.approve().json()["state"], "filed")
        self.assertIn("sum(items)", json.dumps(self.jira.got[0]["body"]["fields"]["description"]))

    def test_a_removed_fix_is_not_filed(self):
        with answers(GOOD):
            self.client.post(f"/api/tickets/{self.ticket.id}/fix", json={})
        self.assertNotIn("fix", self.client.post(f"/api/tickets/{self.ticket.id}/fix/discard", json={}).json()["draft"])
        self.approve()
        self.assertNotIn("Suggested fix", json.dumps(self.jira.got[0]["body"]["fields"]["description"]))

    def test_no_usable_fix_leaves_the_draft_as_it_was(self):
        before = row(Ticket, id=self.ticket.id).draft
        with answers(*[{"diff": "bad", "explanation": "bad"}] * 3):
            res = self.client.post(f"/api/tickets/{self.ticket.id}/fix", json={})
        self.assertEqual(res.status_code, 502)
        self.assertIn("not affected", res.json()["detail"])
        self.assertEqual(row(Ticket, id=self.ticket.id).draft, before)
