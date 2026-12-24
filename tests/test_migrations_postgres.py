"""T-059: the migrations on the database production uses. Needs an EMPTY local PostgreSQL with pgvector in
MIGRATIONS_DATABASE_URL (CI's migrations job starts one); skipped without it. It drops every table there, so any host but
this machine is refused."""
import os
import unittest
from datetime import datetime, timezone

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.agent_db import AgentBase, RiskAssessment
from backend.db import Base, Project, User

URL = os.environ.get("MIGRATIONS_DATABASE_URL", "")
TABLES = set(Base.metadata.tables) | set(AgentBase.metadata.tables)


@unittest.skipUnless(URL, "needs MIGRATIONS_DATABASE_URL, an empty local PostgreSQL with pgvector")
class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if make_url(URL).host not in ("localhost", "127.0.0.1"):
            raise RuntimeError("MIGRATIONS_DATABASE_URL must be on this machine: this test drops every table")
        cls.engine = create_engine(URL)
        cls.addClassCleanup(cls.engine.dispose)
        if inspect(cls.engine).get_table_names():
            raise RuntimeError("MIGRATIONS_DATABASE_URL must be an empty database")
        cls.config = Config("alembic.ini")
        cls.config.attributes["configure_logger"] = False
        cls.config.set_main_option("sqlalchemy.url", URL.replace("%", "%%"))

    def tables(self) -> set[str]:
        return set(inspect(self.engine).get_table_names()) - {"alembic_version"}

    def test_up_check_data_down_and_up_again(self):
        command.upgrade(self.config, "head")
        self.assertEqual(self.tables(), TABLES)
        command.check(self.config)  # raises when the models and the migrated tables differ

        # real rows through the app's models: types, defaults and foreign keys as PostgreSQL enforces them
        now = datetime.now(timezone.utc)
        with Session(self.engine) as db:
            user = User(email="a@team.test", name="Ä 测试", password_hash="x")
            db.add(user)
            db.flush()
            project = Project(user_id=user.id, repo="demo/shop", jira_key="QA", jira_name="QA Board")
            db.add(project)
            db.flush()
            db.add(RiskAssessment(project_id=project.id, repo="demo/shop", pr_number=1, head_sha="a" * 40))
            db.commit()
            self.assertEqual(db.query(User).one().name, "Ä 测试")
            self.assertGreaterEqual(db.query(RiskAssessment).one().created_at, now.replace(microsecond=0))

        command.downgrade(self.config, "base")
        self.assertEqual(self.tables(), set())
        command.upgrade(self.config, "head")
        self.assertEqual(self.tables(), TABLES)

    def test_one_step_at_a_time_from_the_first(self):
        from alembic.script import ScriptDirectory
        command.upgrade(self.config, "head")
        steps = [r.revision for r in ScriptDirectory.from_config(self.config).walk_revisions()]
        for _ in steps:
            command.downgrade(self.config, "-1")
        self.assertEqual(self.tables(), set())
        for _ in steps:
            command.upgrade(self.config, "+1")
        with self.engine.connect() as c:
            self.assertEqual(c.execute(text("select version_num from alembic_version")).scalar(), steps[0])


if __name__ == "__main__":
    unittest.main()
