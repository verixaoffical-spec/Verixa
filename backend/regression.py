"""T-120 Regression Comparison: every test of a run against the same test in an earlier run.

Tags: new failure (passed before, fails now: a regression), fixed, still failing, still passing, new test, removed test,
pending (deployment_pending: staging was not on the commit), skipped. Reads only; no stored result changes.
Ported from the verixa-fyp2 branch of verixa-uni.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_db import TestResultRow, TestRun, Ticket

FAILED = ("failed", "timedOut", "interrupted")


def previous(db: Session, run: TestRun) -> TestRun | None:
    """The run to compare with: the newest earlier completed run of the same kind, of the same pull request if it has
    one, else of the repository (so a PR's first run is compared with the last run before it)."""
    base = select(TestRun).where(TestRun.project_id == run.project_id, TestRun.kind == run.kind, TestRun.status == "completed",
                                 TestRun.id < run.id).order_by(TestRun.id.desc()).limit(1)
    same_pr = db.scalar(base.where(TestRun.pr_number == run.pr_number)) if run.pr_number else None
    return same_pr or db.scalar(base)


def tag(old: TestResultRow | None, new: TestResultRow | None) -> str:
    if new is None:
        return "removed test"
    if old is None:
        return "new test"
    if new.classification == "deployment_pending":
        return "pending"
    if new.status == "skipped":
        return "skipped"
    was, now = old.status in FAILED, new.status in FAILED
    return ("still failing" if was else "new failure") if now else ("fixed" if was else "still passing")


def _brief(run: TestRun) -> dict:
    return {"run_id": run.run_id, "pr_number": run.pr_number, "head_sha": run.head_sha, "kind": run.kind,
            "created_at": run.created_at.isoformat() if run.created_at else None}


def compare(db: Session, before: TestRun, after: TestRun) -> dict:
    def results(run: TestRun) -> dict[str, TestResultRow]:
        return {r.test_id: r for r in db.scalars(select(TestResultRow).where(TestResultRow.run_id == run.id))}
    old, new = results(before), results(after)
    tickets = {t.test_id: t.id for t in db.scalars(select(Ticket).where(Ticket.run_id == after.id))}
    rows = []
    for test_id in sorted(set(old) | set(new)):
        o, n = old.get(test_id), new.get(test_id)
        rows.append({"test_id": test_id, "title": (n or o).title, "file": (n or o).file, "tag": tag(o, n),  # type: ignore[union-attr]
                     "before": o.status if o else None, "after": n.status if n else None,
                     "ticket_id": tickets.get(test_id)})
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["tag"]] = summary.get(r["tag"], 0) + 1
    order = ["new failure", "still failing", "fixed", "new test", "removed test", "pending", "skipped", "still passing"]
    rows.sort(key=lambda r: order.index(r["tag"]))
    return {"before": _brief(before), "after": _brief(after), "rows": rows, "summary": summary}
