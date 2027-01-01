"""The Manager rejects statements the pull request never gave (eval case E1 said "tests pass" for an empty PR and was
approved) and file names that are not in the change, but allows a pass claim when CI's checks really passed."""
import unittest

from agents.manager import unstated

FACTS = {"title": "Fix cart total", "diff_summary": "shop/cart.py (+1/-1)\n-total = sum(items[1:])\n+total = sum(items)",
         "risk_factors": ["size: 1 file(s), 2 lines changed"], "modules_touched": ["shop"]}


class Unstated(unittest.TestCase):
    def test_the_e1_answer_is_rejected(self):
        self.assertIn("tests pass", unstated("The change is small and tests pass.", FACTS))

    def test_deployment_and_user_reports_are_rejected(self):
        self.assertTrue(unstated("It was already deployed to users.", FACTS))
        self.assertTrue(unstated("Users reported a wrong total.", FACTS))

    def test_a_file_outside_the_change_is_rejected(self):
        self.assertIn("payments.py", unstated("It also changes shop/payments.py.", FACTS))

    def test_a_true_answer_passes(self):
        self.assertIsNone(unstated("shop/cart.py now sums every item; cart.py had skipped the first.", FACTS))

    def test_a_pass_claim_is_allowed_when_ci_passed(self):
        facts = {**FACTS, "risk_factors": ["ci: all 4 check(s) passed"]}
        self.assertIsNone(unstated("CI passed and the tests pass on this commit.", facts))
