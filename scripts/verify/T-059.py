"""T-059 The migrations and every unit test on PostgreSQL with pgvector.

Asserts:
  1. .github/workflows/ci.yml has the postgres job: pgvector's image, the migration test, and the whole unit suite with
     TEST_DATABASE_URL. The proof that they pass is that job's result on the pull request, not this script.
  2. With MIGRATIONS_DATABASE_URL set (an empty PostgreSQL with pgvector on this machine): the migrations go up, match the
     models, hold real rows, go down and up again, also one step at a time.
  3. Negative: the migration test refuses a database on another machine, because it drops every table.
"""
import os
import subprocess

import _verify_common as v

ci = "\n".join(p.read_text(encoding="utf-8") for p in (v.ROOT / ".github" / "workflows").glob("*.yml"))
for part in ("pgvector/pgvector:", "tests.test_migrations_postgres", "TEST_DATABASE_URL="):
    v.check(f"CI has {part}", part in ci)
if os.environ.get("MIGRATIONS_DATABASE_URL"):
    v.unit("tests.test_migrations_postgres", at_least=2, label="migrations on PostgreSQL")
else:
    print("     NOT run here: the migrations themselves (no MIGRATIONS_DATABASE_URL). See CI's postgres job")
r = subprocess.run([v.PY, "-m", "unittest", "tests.test_migrations_postgres"], cwd=v.ROOT, capture_output=True, text=True, timeout=120,
                   env={**os.environ, "MIGRATIONS_DATABASE_URL": "postgresql+psycopg://u:p@db.example.com/x"})
v.check("negative: a database on another machine is refused", r.returncode != 0 and "must be on this machine" in r.stderr, r.stderr[-300:])
r = subprocess.run([v.PY, "-m", "ruff", "check", "tests/test_migrations_postgres.py", "scripts/verify/T-059.py"], cwd=v.ROOT, capture_output=True, text=True)
v.check("ruff is clean on the new files", r.returncode == 0, r.stdout[-300:])
v.done()
