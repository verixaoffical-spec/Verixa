"""T-058: uploaded tests run in a container that reaches only staging. The container tests need Linux with Docker and the
image, so they run when SANDBOX_TESTS=1 (CI's sandbox job); the others run everywhere."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import httpx

from backend import sandbox
from backend.newman_runner import run_newman
from backend.playwright_runner import NODE_MODULES, RunStatus, TestStatus, run_playwright

ROOT = Path(__file__).resolve().parent.parent
SPEC = ("import { test, expect } from '@playwright/test';\n"
        "test('home', async ({ page }) => { await page.goto('/'); await expect(page.locator('h1')).toHaveText('Shop'); });\n"
        "test('broken', async ({ page }) => { await page.goto('/'); await expect(page.locator('h1')).toHaveText('Other', { timeout: 500 }); });\n"
        "test('elsewhere', async ({ page }) => { const r = await page.goto('%s'); expect(r!.status()).toBe(403); });\n")


class Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        body = f"<h1>Shop</h1>{self.headers['Host']}{self.path}".encode()
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def site(case: unittest.TestCase) -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return f"127.0.0.1:{server.server_port}"


def settings(**values: str):
    return mock.patch.dict(os.environ, {"TEST_SANDBOX": "", "SANDBOX_ALLOWED_HOSTS": "", **values})


class NetworkFilterTests(unittest.TestCase):
    def proxy(self, *hosts: str) -> str:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(["node", str(sandbox.SCRIPT), "proxy", str(port), *hosts], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        assert proc.stdout
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        return f"http://127.0.0.1:{port}"

    def test_only_staging_is_reached(self):
        staging, other = site(self), site(self)
        with httpx.Client(proxy=self.proxy(staging), trust_env=False) as client:
            ok = client.get(f"http://{staging}/a?b=1")
            self.assertEqual((ok.status_code, ok.text), (200, f"<h1>Shop</h1>{staging}/a?b=1"))
            for url in (f"http://{other}/", "http://169.254.169.254/latest/meta-data", "http://example.com/", "http://localhost:1/"):
                self.assertEqual(client.get(url).status_code, 403, url)
            with self.assertRaises(httpx.ProxyError):  # https goes through CONNECT
                client.get("https://example.com/")

    def test_an_extra_host_never_leads_inside(self):
        staging, other = site(self), site(self)
        port = other.split(":")[1]
        with httpx.Client(proxy=self.proxy(staging, other, f"localhost:{port}", "169.254.169.254"), trust_env=False) as client:
            self.assertEqual(client.get(f"http://{other}/").status_code, 403)
            self.assertEqual(client.get(f"http://localhost:{port}/").status_code, 502)  # the name's own address is checked
            self.assertEqual(client.get("http://169.254.169.254/").status_code, 403)

    def test_cloud_metadata_is_refused_even_as_staging(self):
        with httpx.Client(proxy=self.proxy("169.254.169.254:80"), trust_env=False) as client:
            self.assertEqual(client.get("http://169.254.169.254/").status_code, 403)


class SettingsTests(unittest.TestCase):
    def test_a_typing_mistake_or_a_missing_docker_runs_nothing(self):
        for value, words in (("dokcer", "Use docker"), ("docker", "needs a Linux server with Docker")):
            with self.subTest(value), tempfile.TemporaryDirectory() as tmp, settings(TEST_SANDBOX=value), \
                    mock.patch.object(sandbox.shutil, "which", lambda name: None if name == "docker" else name), \
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started")):
                run = run_playwright({"a.spec.ts": SPEC % "/"}, "http://localhost:1", evidence_root=Path(tmp))
                self.assertEqual(run.status, RunStatus.error)
                self.assertIn(words, run.reason or "")
                col = json.dumps({"info": {"name": "c", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
                                  "item": [{"name": "r", "request": {"method": "GET", "url": "{{baseUrl}}/"}}]})
                api = run_newman("c.postman_collection.json", col, "http://localhost:1", evidence_root=Path(tmp))
                self.assertEqual(api.status, RunStatus.error, api.reason)
                self.assertIn(words, api.reason or "")

    def test_the_container_gets_no_network_no_rights_and_no_secrets(self):
        with settings(SECRET_KEY="must-not-leak-1234567"):
            cmd = sandbox.docker_command("n", ["x.js"], Path("/w"), [Path("/e")], Path("/s"), NODE_MODULES)
        text = " ".join(cmd)
        for part in ("--network none", "--read-only", "--cap-drop ALL", "no-new-privileges", "--pids-limit", "--memory 2g"):
            self.assertIn(part, text)
        self.assertNotIn("must-not-leak", text)
        self.assertEqual(sum(a.startswith("type=bind") for a in cmd), 5)
        self.assertNotIn(f"src={ROOT},", text)

    def test_the_staging_address_becomes_a_host_and_port(self):
        with settings(SANDBOX_ALLOWED_HOSTS="cdn.example.com, auth.example.com:8443"):
            self.assertEqual(sandbox.allowed("https://staging.shop.com/x"), ["staging.shop.com:443", "cdn.example.com", "auth.example.com:8443"])
        with settings():
            self.assertEqual(sandbox.allowed("http://localhost:8030"), ["localhost:8030"])

    @unittest.skipIf(sys.platform == "win32", "links and pipes need Linux")
    def test_links_and_pipes_left_behind_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            kept, secret = Path(tmp, "run", "sub"), Path(tmp, "secret")
            kept.mkdir(parents=True)
            secret.write_text("s")
            (kept / "real.txt").write_text("r")
            (kept / "result.json").symlink_to(secret)
            (kept / "dir").symlink_to(tmp)
            os.mkfifo(kept / "report.json")
            sandbox.drop_specials(Path(tmp, "run"))
            self.assertEqual([p.name for p in kept.iterdir()], ["real.txt"])
            self.assertEqual(secret.read_text(), "s")


ATTACK = """
const fs = require('fs'), net = require('net'), out = {};
const read = p => { try { return fs.readFileSync(p, 'utf8').length; } catch (e) { return e.code; } };
out.secret = read(process.argv[2]);
out.app = read(process.argv[3]);
out.env = Object.keys(process.env).filter(k => /SECRET|TOKEN|KEY|DATABASE/.test(k));
out.uid = process.getuid();
try { fs.writeFileSync('/usr/x', 'x'); out.system = 'written'; } catch (e) { out.system = e.code; }
try { fs.writeFileSync(process.argv[4] + '/x', 'x'); out.modules = 'written'; } catch (e) { out.modules = e.code; }
fs.symlinkSync(process.argv[2], 'report.json');
const [host, port] = process.argv[5].split(':');
const dial = (h, p) => new Promise(r => { const s = net.connect({ host: h, port: p, timeout: 3000 }, () => { r('open'); s.destroy(); });
  s.on('error', e => r(e.code)); s.on('timeout', () => { r('timeout'); s.destroy(); }); });
(async () => {
  out.direct = await dial(host, +port); out.internet = await dial('1.1.1.1', 443); out.metadata = await dial('169.254.169.254', 80);
  console.log('RESULT' + JSON.stringify(out));
})();
"""


@unittest.skipUnless(os.environ.get("SANDBOX_TESTS") == "1", "needs Linux with Docker: set SANDBOX_TESTS=1")
class ContainerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patch = settings(TEST_SANDBOX="docker", SECRET_KEY="must-not-leak-1234567")
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_hostile_program_reaches_nothing(self):
        staging, secret, work = site(self), self.tmp / "secret", self.tmp / "work"
        secret.write_text("the server's secret")
        work.mkdir()
        (work / "attack.js").write_text(ATTACK)
        args = [str(work / "attack.js"), str(secret), str(ROOT / "backend" / "main.py"), str(NODE_MODULES), staging]
        with sandbox.program(args, f"http://{staging}", work, [], NODE_MODULES) as box:
            done = subprocess.run(box.cmd, env=box.env, capture_output=True, text=True, timeout=120)
        self.assertIn("RESULT", done.stdout, done.stderr)
        got = json.loads(done.stdout.split("RESULT")[1])
        self.assertEqual((got["secret"], got["app"], got["env"]), ("ENOENT", "ENOENT", []))
        self.assertEqual((got["system"], got["modules"]), ("EROFS", "EROFS"))
        self.assertEqual(got["uid"], os.getuid())
        for way in ("direct", "internet", "metadata"):
            self.assertNotIn(got[way], ("open",), way)
        self.assertFalse((work / "report.json").is_symlink())

    def test_real_tests_give_the_same_results_as_without_it(self):
        staging, other = site(self), site(self)
        run = run_playwright({"a.spec.ts": SPEC % f"http://{other}/"}, f"http://{staging}", evidence_root=self.tmp)
        self.assertEqual(run.status, RunStatus.completed, run.reason)
        self.assertEqual([t.status for t in run.tests], [TestStatus.passed, TestStatus.failed, TestStatus.passed], run.tests)
        kinds = {kind for _, kind, _ in run.evidence()}
        self.assertEqual(kinds, {"screenshot", "trace", "console", "network"})
        col = json.dumps({"info": {"name": "c", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"}, "item": [
            {"name": "home", "request": {"method": "GET", "url": "{{baseUrl}}/"}, "event": [{"listen": "test", "script": {"exec": [
                "pm.test('ok', () => pm.response.to.have.status(200));"]}}]}]})
        api = run_newman("c.postman_collection.json", col, f"http://{staging}", evidence_root=self.tmp)
        self.assertEqual((api.status, [t.status for t in api.tests]), (RunStatus.completed, [TestStatus.passed]), api.reason)

    def test_a_run_past_its_limit_leaves_no_container(self):
        staging = site(self)
        work = self.tmp / "work"
        work.mkdir()
        (work / "wait.js").write_text("setInterval(() => {}, 1000)")
        with sandbox.program([str(work / "wait.js")], f"http://{staging}", work, [], NODE_MODULES) as box:
            proc = subprocess.Popen(box.cmd, env=box.env)
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=8)
            name = box.container
        proc.wait(timeout=30)
        left = subprocess.run(["docker", "ps", "-aq", "--filter", f"name={name}"], capture_output=True, text=True)
        self.assertEqual(left.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
