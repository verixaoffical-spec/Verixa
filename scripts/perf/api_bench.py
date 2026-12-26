"""T-057: times the dashboard's main read endpoints on a seeded local SQLite database, and counts SQL per request.

Run with:  python scripts/perf/api_bench.py [--out file.json] [--runs N]
Never touches the database in .env: DATABASE_URL is set to a SQLite file in a temp folder before backend is imported.
"""
import argparse
import base64
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DB_FILE = Path(tempfile.gettempdir()) / "verixa-api-bench.db"
os.environ["DATABASE_URL"] = "sqlite:///" + str(DB_FILE).replace("\\", "/")
os.environ["PUBLIC_URL"] = "http://testserver"
os.environ["AGENT_TRACE_FILE"] = str(Path(tempfile.gettempdir()) / "verixa-bench-trace.jsonl")
os.environ["AGENT_TRACE_CONSOLE"] = "0"
for name in ("SECRET_KEY", "WEBHOOK_SECRET", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET",
             "ATLASSIAN_CLIENT_ID", "ATLASSIAN_CLIENT_SECRET"):
    os.environ.setdefault(name, "bench-value-for-" + name.lower())
(ROOT / "frontend" / "dist").mkdir(parents=True, exist_ok=True)  # main.py needs the folder; it is gitignored

from itsdangerous import TimestampSigner  # noqa: E402
from sqlalchemy import event  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.agent_db import (AgentBase, AgentStep, Approval, EvidenceRow, PrFileSnapshot, PullRequest,  # noqa: E402
                              RiskAssessment, TestDraft, TestResultRow, TestRun, Ticket, dump, init_agent_db)
from backend.db import Base, Project, SessionLocal, User, engine, init_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.settings import settings  # noqa: E402

PRS, ANALYSES, APPROVALS, RUNS_PER, RESULTS_PER, STEPS = 300, 2000, 60, 2, 17, 3000
LABELS = ("High", "Medium", "Low")
STATES = ("scored", "scored", "scored", "needs_human_review", "failed")


def seed() -> int:
    assert engine.dialect.name == "sqlite"
    AgentBase.metadata.drop_all(engine)
    Base.metadata.drop_all(engine)
    init_db()
    init_agent_db()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        user = User(email="bench@example.com", name="Bench")
        db.add(user)
        db.flush()
        project = Project(user_id=user.id, repo="bench/shop", jira_key="QA", jira_name="QA", webhook_verified_at=now)
        db.add(project)
        db.flush()
        pid, repo = project.id, project.repo
        db.add_all(PullRequest(project_id=pid, repo=repo, number=n, title=f"PR {n}", author=f"dev{n % 12}",
                               state="open", html_url=f"https://github.com/{repo}/pull/{n}", head_sha=f"{n:040x}",
                               head_ref=f"feature/{n % 40}", base_ref="main", gh_created_at=now - timedelta(hours=n * 7),
                               gh_updated_at=now - timedelta(hours=n * 3), listed_at=now) for n in range(1, PRS + 1))
        analyses = []
        for i in range(ANALYSES):
            n = i % PRS + 1
            at = now - timedelta(minutes=i * 60)  # about 83 days of history
            label = LABELS[i % 3]
            analyses.append(RiskAssessment(
                project_id=pid, repo=repo, pr_number=n, head_sha=f"{i:040x}", title=f"PR {n}", author=f"dev{n % 12}",
                pr_url=f"https://github.com/{repo}/pull/{n}", state=STATES[i % 5], risk_label=label, base_label=label,
                score=i % 10, module=f"src/mod{n % 15}", modules_touched=dump([f"src/mod{n % 15}", f"src/lib{n % 7}"]),
                files_changed=5, lines_changed=120, past_defects=1, sensitivity="Medium", scoring_basis="rules",
                risk_factors=dump(["auth", "payments"] * 5), reasoning="x" * 1500, test_areas=dump(["checkout"] * 5),
                model_used="groq/llama", attempts=1, errors=dump([]), created_at=at, updated_at=at + timedelta(seconds=40)))
        db.add_all(analyses)
        db.flush()
        files = json.dumps({"version": 1, "files": [{"path": f"src/mod{k}/f{k}.ts", "risk": LABELS[k % 3]} for k in range(25)]})
        db.add_all(PrFileSnapshot(assessment_id=a.id, head_sha=a.head_sha, data=files) for a in analyses[:PRS])
        db.add_all(AgentStep(repo=repo, pr_number=i % PRS + 1, run_id=f"r{i // 10}", at=now - timedelta(minutes=i),
                             event="manager.validated", stage="manager", level="info", text="step " * 20, done=False)
                   for i in range(STEPS))
        for k in range(APPROVALS):
            n = k % 20 + 1
            ap = Approval(project_id=pid, repo=repo, pr_number=n, head_sha=f"{k:040x}", gate="run", approved_by=user.id,
                          state="results_ready", created_at=now - timedelta(hours=k), finished_at=now - timedelta(hours=k))
            db.add(ap)
            db.flush()
            for r in range(RUNS_PER):
                run = TestRun(run_id=f"run-{k}-{r}", project_id=pid, repo=repo, pr_number=n, head_sha=ap.head_sha,
                              kind="playwright" if r == 0 else "newman", environment="staging", base_url="https://s.example",
                              status="completed", deployment="current", evidence_dir=f"run-{k}-{r}", approval_id=ap.id,
                              started_at=now, finished_at=now)
                db.add(run)
                db.flush()
                results = [TestResultRow(run_id=run.id, test_id=f"t{j}", title=f"test {j}", file="a.spec.ts", line=j,
                                         status="failed" if j % 5 == 0 else "passed",
                                         classification="real_bug" if j % 5 == 0 else None, attempts=1, duration_ms=300)
                           for j in range(RESULTS_PER)]
                db.add_all(results)
                db.flush()
                db.add_all(EvidenceRow(result_id=t.id, kind="screenshot", path=f"{t.test_id}.png") for t in results)
                db.add_all(Ticket(project_id=pid, repo=repo, pr_number=n, run_id=run.id, test_id=t.test_id, title="Bug",
                                  severity="High", basis="agent_approved", draft="{}") for t in results if t.status == "failed")
            db.add_all(TestDraft(project_id=pid, repo=repo, pr_number=n, area="checkout", kind="ui", priority="high",
                                 name=f"d{k}-{j}.spec.ts", content="test()", source="template", compiled=True)
                       for j in range(3))
        db.commit()
        return user.id


def cookie(uid: int) -> str:
    data = base64.b64encode(json.dumps({"uid": uid, "ver": 0, "auth_at": int(time.time())}).encode())
    return TimestampSigner(str(settings.secret_key)).sign(data).decode()


ENDPOINTS = [
    "/api/session",
    "/api/analysis/pull-requests",
    "/api/analysis/overview?days=30",
    "/api/analysis/overview?days=90",
    "/api/analysis/repo-pulls",
    "/api/runs?limit=50",
    "/api/runs?pr_number=1",
    "/api/workflow?pr_number=1",
    "/api/tickets",
    "/api/drafts?pr_number=1",
    "/api/analysis/pull-requests/1/log",
]


def bench(runs: int) -> list[dict]:
    statements = [0]
    event.listen(engine, "before_cursor_execute", lambda *a: statements.__setitem__(0, statements[0] + 1))
    out = []
    with TestClient(app) as client:
        client.cookies.set("session", cookie(seed()))
        for path in ENDPOINTS:
            res = client.get(path)
            assert res.status_code == 200, (path, res.status_code, res.text[:200])
            times = []
            for _ in range(runs):
                statements[0] = 0
                start = time.perf_counter()
                client.get(path)
                times.append((time.perf_counter() - start) * 1000)
            times.sort()
            out.append({"endpoint": path, "median_ms": round(statistics.median(times), 2),
                        "p95_ms": round(times[min(len(times) - 1, int(len(times) * 0.95))], 2),
                        "sql": statements[0], "bytes": len(res.content)})
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(Path(__file__).with_name("api_bench.json")))
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()
    rows = bench(args.runs)
    print(f"{'endpoint':42} {'median ms':>10} {'p95 ms':>9} {'sql':>5} {'bytes':>9}")
    for r in rows:
        print(f"{r['endpoint']:42} {r['median_ms']:>10} {r['p95_ms']:>9} {r['sql']:>5} {r['bytes']:>9}")
    Path(args.out).write_text(json.dumps({"runs": args.runs, "volume": {"pull_requests": PRS, "analyses": ANALYSES,
                              "approvals": APPROVALS, "results": APPROVALS * RUNS_PER * RESULTS_PER, "agent_steps": STEPS},
                              "endpoints": rows}, indent=2) + "\n", encoding="utf-8")
    engine.dispose()
    DB_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
