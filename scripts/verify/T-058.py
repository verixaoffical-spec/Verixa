"""T-058 Uploaded tests run in a container that reaches only staging (closes D-018).

Asserts:
  1. tests/test_sandbox.py: the network filter lets only the staging site through (cloud metadata never, extra hosts never
     to a private address); a wrong TEST_SANDBOX value or a missing Docker runs nothing; the container command.
  2. On Linux with Docker: a hostile program finds no secret, no app file and no network, and leaves no link behind; real
     Playwright and Postman tests give the same results; a stopped run leaves no container. CI's sandbox job runs these
     on every pull request; on another machine this script says that they were left out.
  3. The runners without the sandbox still pass their own tests.
"""
import os
import shutil
import sys

import _verify_common as v

container = sys.platform != "win32" and shutil.which("docker") is not None
if container:
    os.environ["SANDBOX_TESTS"] = "1"
v.unit("tests.test_sandbox", at_least=10, label="sandbox: filter, settings" + (", container" if container else ""))
if not container:
    print("     NOT run here: the container tests (no Linux with Docker). See CI's sandbox job")
v.unit("tests.test_playwright_runner", "tests.test_newman_runner", "tests.test_runner_accuracy", at_least=30,
       label="the runners without the sandbox still pass")
v.lint(["backend/sandbox.py", "backend/playwright_runner.py", "backend/newman_runner.py", "tests/test_sandbox.py",
        "scripts/verify/T-058.py"], ["backend/sandbox.py", "backend/playwright_runner.py", "backend/newman_runner.py"])
v.done()
