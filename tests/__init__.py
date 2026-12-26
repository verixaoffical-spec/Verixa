# The tests use their own database, never the one in .env. Set TEST_DATABASE_URL to run them on PostgreSQL.
import atexit
import os
import shutil
import sys
import tempfile

# Every test process has a folder of its own, so two runs at once on one computer never share a database or a trace file.
_FOLDER = tempfile.mkdtemp(prefix="verixa-tests-")


def _clean_up():
    if "backend.db" in sys.modules:
        sys.modules["backend.db"].engine.dispose()  # Windows does not remove an open file
    shutil.rmtree(_FOLDER, ignore_errors=True)


atexit.register(_clean_up)

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or (
    "sqlite:///" + os.path.join(_FOLDER, "tests.db").replace("\\", "/"))
os.environ["PUBLIC_URL"] = "http://testserver"
# The agents' trace stays out of the real log and out of the test output.
os.environ["AGENT_TRACE_FILE"] = os.path.join(_FOLDER, "trace.jsonl")
os.environ["AGENT_TRACE_CONSOLE"] = "0"
# The agent's CI read calls GitHub, so it is off unless a test turns it on and fakes GitHub.
os.environ["AGENT_CI_CHECK"] = "0"
# Hardening item 6: one process runs hundreds of tests in the same hour. test_limits.py sets the limits it needs.
os.environ["AI_PER_HOUR"] = os.environ["TEST_RUNS_PER_HOUR"] = "1000000"
os.environ["MODEL_BREAK_AFTER"] = "1000000"  # hardening 24: fake models fail on purpose; test_circuit_breaker turns it on
for name in ("SECRET_KEY", "WEBHOOK_SECRET", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET",
             "ATLASSIAN_CLIENT_ID", "ATLASSIAN_CLIENT_SECRET"):
    os.environ.setdefault(name, "test-value-for-" + name.lower())
# T-019: the same run here as in CI, which has no .env. Set empty (not deleted) so backend's load_dotenv, which never
# overrides, cannot fill them from .env: no real provider key, no model chain or keyword override from this machine.
for name in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GITHUB_TOKEN",
             "ANALYSIS_MODELS", "SELECT_MODELS", "CLASSIFY_MODELS", "DRAFT_MODELS",
             "HIGH_RISK_KEYWORDS", "MEDIUM_RISK_KEYWORDS", "RISK_QUESTIONS", "IMPACT_REVIEW", "AGENT_IMPACT_CHECK", "JUDGMENT_CHECK", "REPORT_MODELS",
             "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM",  # a test never sends a real email
             "JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "STAGING_BASE_URL"):
    os.environ[name] = ""

# T-094: model_calls and agent_steps rows are written on a background thread. Wait for queued rows before any test
# drops the tables, so a late write never races the drop (SQLite "database is locked" or "no such table").
from sqlalchemy import Engine, MetaData, text  # noqa: E402

_drop_all = MetaData.drop_all


def _drop_all_after_writes(self, *args, **kwargs):
    from backend import model_calls  # imported late: the settings above must be in place first
    model_calls.flush(5)
    bind = args[0] if args else kwargs.get("bind")
    if isinstance(bind, Engine) and bind.dialect.name == "postgresql":
        # T-059: the agents' tables point at the app's, and a test that drops only one set is refused by PostgreSQL
        with bind.begin() as db:
            for name in self.tables:
                db.execute(text(f'DROP TABLE IF EXISTS "{name}" CASCADE'))
        return None
    return _drop_all(self, *args, **kwargs)


MetaData.drop_all = _drop_all_after_writes

# T-059: on PostgreSQL the agents' sessions use a pool that belongs to one event loop, like the server has. Each test has
# a loop of its own, so here every use opens its own connection. The pool's settings are tested on example.invalid.
if os.environ["DATABASE_URL"].startswith("postgres"):
    import sqlalchemy.ext.asyncio as sa_async
    from sqlalchemy.pool import NullPool

    _create_async_engine = sa_async.create_async_engine

    def _unpooled(url, **kwargs):
        if url.host != "example.invalid":
            kwargs = {k: v for k, v in kwargs.items() if k not in ("pool_size", "max_overflow", "pool_recycle")} | {"poolclass": NullPool}
        return _create_async_engine(url, **kwargs)

    sa_async.create_async_engine = _unpooled
