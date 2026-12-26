"""Hardening 31: every answer says how long it took; JSON logs carry one line per request for P95."""
import importlib.util
import io
import json
import logging
import os
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import latency
from backend.logs import JsonFormatter
from backend.main import app

_spec = importlib.util.spec_from_file_location("p95", Path(__file__).resolve().parent.parent / "scripts" / "p95.py")
p95 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p95)


class LatencyTests(unittest.TestCase):
    def test_every_answer_has_server_timing(self):
        res = TestClient(app).get("/api/session")
        self.assertRegex(res.headers["server-timing"], r"^app;dur=\d+(\.\d)?$")

    def test_json_line_names_the_route_template_not_the_id(self):
        out = io.StringIO()
        handler = logging.StreamHandler(out)
        handler.setFormatter(JsonFormatter())
        latency.log.addHandler(handler)
        self.addCleanup(latency.log.removeHandler, handler)
        with mock.patch.object(latency.log, "level", logging.INFO), mock.patch.dict(os.environ, {"LOG_FORMAT": "json"}):
            TestClient(app).get("/api/tickets/123456")
        line = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual((line["method"], line["route"]), ("GET", "/api/tickets/{ticket_id}"))
        self.assertIsInstance(line["ms"], float)

    def test_p95_script(self):
        rows = [json.dumps({"logger": "verixa.http", "method": "GET", "route": "/a", "ms": ms}) for ms in range(1, 101)]
        rows += ["not json", json.dumps({"logger": "other", "ms": 9})]
        self.assertEqual(p95.summary(rows), {"GET /a": (100, 50.0, 95.0)})
        self.assertEqual(p95.percentile([7.0], 95), 7.0)
