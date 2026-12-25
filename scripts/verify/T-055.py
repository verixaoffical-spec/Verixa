"""T-055 A short GitHub problem does not fail an analysis, and a server restart does not leave one running for ever.

Asserts (tests/test_restart_and_retry.py; GitHub is faked at the network, the server start and the database are real):
  1. A dropped connection, a 5xx and a short rate limit are tried again, at most three times in all, waiting as long as
     GitHub asks. The whole read has a time limit.
  2. Rows left queued or running by a stopped server are marked failed at the next start, with what to do, and can be run again.
  3. The modules that read GitHub (CI, code impact, the pull request list, the agent) still pass.
Negative: 401, 403 without a rate limit, 404 and 422 are never asked twice, an hour-long limit is an error at once, and a
finished analysis is untouched by a restart.
"""
import _verify_common as v

v.unit("tests.test_restart_and_retry", at_least=8, label="retry and restart")
v.unit("tests.test_ci_check", "tests.test_pull_requests", "tests.test_agents_real", "tests.test_code_impact", at_least=40,
       label="everything that reads GitHub")
v.lint(["agents", "backend", "tests/test_restart_and_retry.py", "scripts/verify/T-055.py"], ["agents", "backend"])
v.done()
