"""Hardening 29: LOG_FORMAT=json turns app, uvicorn and agent trace lines into one JSON object each."""
import io
import json
import logging
import os
import unittest
from unittest import mock

from backend import logs


class JsonLogTests(unittest.TestCase):
    def setUp(self):
        saved = [(lg, lg.handlers[:], lg.propagate, lg.level, lg.disabled) for lg in
                 map(logging.getLogger, ("", "uvicorn", "uvicorn.error", "uvicorn.access", "verixa.agents"))]

        def restore():
            for lg, handlers, propagate, level, disabled in saved:
                lg.handlers[:], lg.propagate, lg.level, lg.disabled = handlers, propagate, level, disabled
        self.addCleanup(restore)
        for lg, *_ in saved[1:]:  # a test that ran uvicorn with log_level="warning" leaves these at WARNING
            lg.setLevel(logging.NOTSET)

    def lines(self, emit):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LOG_FORMAT": "json"}), mock.patch("sys.stdout", out):
            logs.setup()
            emit()
        return [json.loads(x) for x in out.getvalue().splitlines()]

    def test_app_access_and_error_lines_are_json(self):
        def emit():
            logging.getLogger("verixa.test_json_logs").warning("disk %s", "low")
            logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", "/api/session", "1.1", 200)
            try:
                raise ValueError("boom")
            except ValueError:
                logging.getLogger("uvicorn.error").exception("failed")
        app, access, error = self.lines(emit)
        self.assertEqual((app["level"], app["logger"], app["msg"]), ("warning", "verixa.test_json_logs", "disk low"))
        self.assertEqual((access["method"], access["path"], access["status"]), ("GET", "/api/session", 200))
        self.assertIn("ValueError: boom", error["error"])  # unpacking three: each line once, not again via a parent

    def test_agent_trace_fields_are_merged(self):
        lines = self.lines(lambda: logging.getLogger("verixa.agents").info("x", extra={"fields": {"event": "agent.start", "run_id": "r1"}}))
        self.assertEqual((lines[0]["event"], lines[0]["run_id"]), ("agent.start", "r1"))

    def test_plain_text_without_the_setting(self):
        root = logging.getLogger()
        before = root.handlers[:]
        with mock.patch.dict(os.environ, {"LOG_FORMAT": ""}):
            logs.setup()
        self.assertEqual(root.handlers, before)
