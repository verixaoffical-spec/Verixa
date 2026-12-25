"""T-090: a provider's line in .env may hold several keys. Sent as one key, the list was refused (401) by Groq and Gemini."""
import os
import unittest
from unittest import mock

from agents import llm
from agents.models import adk_model
from backend.settings import settings


class ProviderKeys(unittest.TestCase):
    def test_the_first_key_of_a_list_is_used(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": " one, two,three", "OPENROUTER_API_KEY": "only"}):
            self.assertTrue(llm._has_key("groq/x") and llm._has_key("openrouter/x"))
            self.assertEqual((os.environ["GROQ_API_KEY"], os.environ["OPENROUTER_API_KEY"]), ("one", "only"))

    def test_adks_own_gemini_client_gets_one_key_too(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "one,two", "GOOGLE_API_KEY": ""}):
            adk_model("gemini/x")
            self.assertEqual(os.environ["GOOGLE_API_KEY"], "one")

    def test_a_list_of_nothing_is_no_key(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": " , "}):
            self.assertFalse(llm._has_key("groq/x"))

    def test_the_tests_never_see_this_machines_email_or_jira_account(self):
        self.assertEqual((settings.smtp_host, settings.jira_base_url), ("", ""))


if __name__ == "__main__":
    unittest.main()
