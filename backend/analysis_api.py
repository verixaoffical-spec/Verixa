"""JSON API for the Risk Analysis screen: `/api/analysis`.

Reads the rows the Analysis Agent wrote and, on request, asks it to score a pull request now.
Every route needs an account, through the same `current_user` dependency the rest of the dashboard
uses, so the session cookie and the 401 contract ("the session is gone") are unchanged.
"""
import json
import logging
from collections import Counter
from collections.abc import Callable
from statistics import median
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from importlib.util import find_spec

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .agent_db import STATES, AgentStep, PrFileSnapshot, RiskAssessment, TestResultRow, TestRun, Ticket, _iso, _load, to_json
from .analysis_service import AgentUnavailable, analyse_now
from .access import ai_work, allow, github_user, project_of, spend
from .api import MAX_INT
from .auth import _check_origin
from .answers import answer
from .db import Project, SessionLocal, User, get_db, step_aside
from .integrations import github_access_token
from .live import describe
from .pr_files import SNAPSHOT_VERSION, group_runs, pr_files, pr_log
from . import long_jobs
from . import pull_requests as repo_pulls
from .accounts import Throttle

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/analysis")

LABELS = ("High", "Medium", "Low")
LOG_STEPS = 2000  # newest steps of one PR shown in its log
forced_lists = Throttle(limit=6, window=60)  # T-096: "Refresh from GitHub" cannot burn the account's GitHub quota


@router.get("/pull-requests")
def pull_requests(limit: int = Query(50, ge=1, le=200),
                  user: User = allow("read"), db: Session = Depends(get_db)):
    """Every pull request the agent has looked at for this account's project, newest first.

    No project connected is not an error: the screen shows its own "connect a repository first"
    state, the same way the Test Library does.
    """
    project = project_of(db, user)
    if not project:
        return {"project": None, "items": [], "counts": {}, "agent_available": find_spec("google.adk") is not None}

    agent = find_spec("google.adk") is not None
    version = (_version(db, project), project.repo, project.jira_key, project.webhook_verified_at, agent)
    return answer((project.id, "pull-requests", limit), version, lambda: _feed(db, project, limit, agent))


def _version(db: Session, project: Project) -> tuple:
    """T-056: changes whenever a saved analysis (or its list of files) of this project is added, changed or removed."""
    rows = db.execute(select(func.count(RiskAssessment.id), func.max(RiskAssessment.id), func.max(RiskAssessment.updated_at))
                      .where(RiskAssessment.project_id == project.id, RiskAssessment.repo == project.repo)).one()
    files = db.execute(select(func.count(PrFileSnapshot.id), func.max(PrFileSnapshot.id))
                       .join(RiskAssessment, RiskAssessment.id == PrFileSnapshot.assessment_id)
                       .where(RiskAssessment.project_id == project.id)).one()
    return (*rows, *files)


def _feed(db: Session, project: Project, limit: int, agent: bool) -> dict:
    # Only the repository connected now: rows from before switching repository are kept, but they are not this screen's.
    mine = (RiskAssessment.project_id == project.id, RiskAssessment.repo == project.repo)
    newest_first = (RiskAssessment.created_at.desc(), RiskAssessment.id.desc())
    rows = db.scalars(select(RiskAssessment).where(*mine).order_by(*newest_first).limit(limit)).all()

    # Counts are over the latest assessment per pull request, so one PR pushed to five times is
    # counted once, at its current risk. They cover every row, whatever the page size.
    latest: dict[int, Any] = {}
    for row in db.execute(select(RiskAssessment.pr_number, RiskAssessment.risk_label, RiskAssessment.state)
                          .where(*mine).order_by(*newest_first)):
        latest.setdefault(row.pr_number, row)
    counts = {label: 0 for label in LABELS}
    for row in latest.values():
        if row.risk_label in counts:
            counts[row.risk_label] += 1

    return {  # plain JSON values only (no datetime or model objects: those would fail in answer())
        "project": {"repo": project.repo, "jira_key": project.jira_key,
                    "webhook_verified": bool(project.webhook_verified_at)},
        "items": [to_json(row) for row in rows],
        "counts": {
            **counts,
            "total": len(latest),
            "pending": sum(1 for r in latest.values() if r.state in ("queued", "running")),
            "scored": sum(1 for r in latest.values() if r.state == "scored"),  # T-036: every status slice from one source
            "needs_review": sum(1 for r in latest.values() if r.state == "needs_human_review"),
            "failed": sum(1 for r in latest.values() if r.state == "failed"),
        },
        "agent_available": agent,
    }


def _modules(r: Any) -> list[str]:  # an analysis row or object
    saved = _load(r.modules_touched, [])
    names = [m for m in saved if isinstance(m, str)] if isinstance(saved, list) else []
    return names or [r.module or "(root)"]


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)  # SQLite gives naive datetimes back


OVERVIEW_COLUMNS = (RiskAssessment.id, RiskAssessment.pr_number, RiskAssessment.title, RiskAssessment.author, RiskAssessment.state,
                    RiskAssessment.risk_label, RiskAssessment.score, RiskAssessment.module, RiskAssessment.modules_touched,
                    RiskAssessment.created_at, RiskAssessment.updated_at)


@router.get("/overview")
def overview(days: int = Query(30), user: User = allow("read"), db: Session = Depends(get_db)):
    """T-084: the Overview's analytics in one answer, from saved analyses only (no GitHub or model call).

    "Now" sections (developers, modules, files, score spread, leaderboard) use each pull request's latest analysis of
    the period, so a PR pushed to five times counts once at its current risk (a PR whose latest analysis is still running
    or failed is left out of them); the trend counts every analysis by UTC day. A bad saved value is skipped, never a 500.
    """
    if days not in (7, 30, 90):
        raise HTTPException(422, "days must be 7, 30 or 90")
    project = project_of(db, user)
    if not project:
        return {"days": days, "trend": [], "developers": [], "modules": [], "files": [], "scores": [],
                "status": {}, "leaderboard": [], "outcomes": {}, "bug_modules": []}
    outcomes = db.execute(select(func.max(TestRun.id), func.max(Ticket.id), func.max(Ticket.filed_at), func.max(Ticket.decided_at))
                          .select_from(TestRun).outerjoin(Ticket, Ticket.run_id == TestRun.id)
                          .where(TestRun.project_id == project.id)).one()  # T-130: new runs and ticket decisions count too
    return answer((project.id, "overview", days), (_version(db, project), project.repo, *outcomes),
                  lambda: _analytics(db, project, days))


def _analytics(db: Session, project: Project, days: int) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    # T-057: the query keeps a day more than the period (on ix_risk_feed), as plain rows of only the columns used here;
    # the exact cut stays in Python, because SQLite gives naive datetimes back
    rows = [r for r in db.execute(select(*OVERVIEW_COLUMNS)
                                  .where(RiskAssessment.project_id == project.id, RiskAssessment.repo == project.repo,
                                         RiskAssessment.created_at >= since - timedelta(days=1))
                                  .order_by(RiskAssessment.created_at.desc(), RiskAssessment.id.desc()))
            if _utc(r.created_at) >= since]
    latest: dict[int, Any] = {}
    for r in rows:
        latest.setdefault(r.pr_number, r)
    labelled = [r for r in latest.values() if r.risk_label in LABELS]

    def by(key: Callable[[Any], list[str]]) -> list[dict]:
        groups: dict[str, dict] = {}
        for r in labelled:
            for name in key(r):
                g = groups.setdefault(name, {"name": name, "High": 0, "Medium": 0, "Low": 0, "total": 0, "prs": []})
                g[r.risk_label] += 1
                g["total"] += 1
                g["prs"].append(r.id)
        return sorted(groups.values(), key=lambda g: (-g["High"], -g["total"], g["name"]))

    files: dict[str, dict] = {}  # from the saved file snapshots (T-094): only commits whose files were read
    ids = {r.id: r for r in labelled}
    for snap in db.scalars(select(PrFileSnapshot).where(PrFileSnapshot.assessment_id.in_(list(ids)))) if ids else []:
        saved = _load(snap.data, {})
        listed = saved.get("files") if isinstance(saved, dict) else None
        for f in listed if isinstance(listed, list) else []:
            if isinstance(f, dict) and isinstance(f.get("path"), str) and f.get("risk") in LABELS:
                g = files.setdefault(f["path"], {"name": f["path"], "High": 0, "Medium": 0, "Low": 0, "total": 0, "prs": []})
                g[f["risk"]] += 1
                g["total"] += 1
                g["prs"].append(snap.assessment_id)

    today = datetime.now(timezone.utc).date()
    trend = {(today - timedelta(days=i)).isoformat(): {"High": 0, "Medium": 0, "Low": 0} for i in range(days - 1, -1, -1)}
    for r in rows:
        day = trend.get(_utc(r.created_at).date().isoformat())
        if day is not None and r.risk_label in LABELS:
            day[r.risk_label] += 1

    finished = [r for r in rows if r.state in ("scored", "needs_human_review", "failed")]
    # updated_at is the result's save, the last write of an analysis
    seconds = [(_utc(r.updated_at) - _utc(r.created_at)).total_seconds() for r in finished]
    # T-130: did the risk label predict what the tests found? Each PR's latest label against all its runs of the period
    numbers = [r.pr_number for r in labelled]
    bugs: Counter = Counter()
    tested: set[int | None] = set()
    if numbers:
        for pr, status, cls in db.execute(select(TestRun.pr_number, TestResultRow.status, TestResultRow.classification)
                                          .outerjoin(TestResultRow, TestResultRow.run_id == TestRun.id)
                                          .where(TestRun.project_id == project.id, TestRun.pr_number.in_(numbers),
                                                 TestRun.created_at >= since - timedelta(days=1))):
            tested.add(pr)
            bugs[pr] += cls == "real_bug" and status in ("failed", "timedOut", "interrupted")
    filed = Counter(db.scalars(select(Ticket.pr_number).where(Ticket.project_id == project.id, Ticket.state == "filed",
                                                             Ticket.pr_number.in_(numbers)))) if numbers else Counter()
    outcomes = {label: {"prs": 0, "tested": 0, "with_bugs": 0, "real_bugs": 0, "tickets": 0} for label in LABELS}
    bug_modules: Counter = Counter()
    for r in labelled:
        o = outcomes[r.risk_label]
        o["prs"] += 1
        o["tested"] += r.pr_number in tested
        o["with_bugs"] += bugs[r.pr_number] > 0
        o["real_bugs"] += bugs[r.pr_number]
        o["tickets"] += filed[r.pr_number]
        if bugs[r.pr_number]:
            bug_modules[r.module or "root"] += bugs[r.pr_number]
    return {  # plain JSON values only
        "days": days,
        "outcomes": outcomes,
        "bug_modules": [{"name": m, "real_bugs": n} for m, n in bug_modules.most_common(10)],
        "trend": [{"day": d, **c} for d, c in trend.items()],
        "developers": by(lambda r: [r.author or "unknown"]),
        "modules": by(_modules),
        "files": sorted(files.values(), key=lambda g: (-g["High"], -g["total"], g["name"]))[:20],
        "scores": [{"score": s, "count": n} for s, n in sorted(Counter(r.score for r in labelled if r.score is not None).items())],
        "status": {"total": len(rows), **{s: sum(1 for r in rows if r.state == s) for s in STATES},
                   "success_rate": round(sum(r.state == "scored" for r in finished) / len(finished), 3) if finished else None,
                   "median_seconds": round(median(seconds), 1) if seconds else None},
        "leaderboard": [{"id": r.id, "pr_number": r.pr_number, "title": r.title, "author": r.author, "score": r.score,
                         "module": r.module}
                        for r in sorted((r for r in labelled if r.risk_label == "High"), key=lambda r: -(r.score or 0))[:10]],
    }


@router.get("/pull-requests/{assessment_id}")
def one_assessment(assessment_id: int = Path(ge=1, le=MAX_INT), user: User = allow("read"),
                   db: Session = Depends(get_db)):
    """One assessment in full. 404 for a row that belongs to somebody else, never 403, so the id
    space of another account cannot be probed."""
    project = project_of(db, user)
    row = db.get(RiskAssessment, assessment_id) if project else None
    if not row or not project or row.project_id != project.id:
        raise HTTPException(404, "No analysis with that id")
    return to_json(row)


def _own_row(db: Session, user: User, assessment_id: int) -> RiskAssessment:
    project = project_of(db, user)
    row = db.get(RiskAssessment, assessment_id) if project else None
    if not row or not project or row.project_id != project.id:
        raise HTTPException(404, "No analysis with that id")
    return row


@router.get("/pull-requests/{assessment_id}/files")
async def changed_files(assessment_id: int = Path(ge=1, le=MAX_INT), user: User = allow("read"),
                        db: Session = Depends(get_db)):
    """T-038: the pull request's changed files with a risk each and the imports between them, read from GitHub now."""
    row = _own_row(db, user, assessment_id)
    saved = db.scalar(select(PrFileSnapshot).where(PrFileSnapshot.assessment_id == row.id))
    # T-094: a commit never changes, so its files are read from GitHub only once. The first read decides: a PR still on
    # the analysed commit is saved; one that already moved on is shown at its newer commit and never saved.
    cached = json.loads(saved.data) if saved else None
    if cached and cached.get("version") == SNAPSHOT_VERSION:  # older rules: read again and replace
        return {**cached, "cached": True}
    project = project_of(db, user)
    assert project  # _own_row found the row through it
    try:
        token = await run_in_threadpool(github_access_token, db, github_user(db, project))
    except InvalidToken:
        raise HTTPException(409, "Your stored GitHub token could not be read. Link GitHub again")
    db.commit()  # T-056: nothing is held while GitHub answers
    step_aside(db)
    try:
        data = await run_in_threadpool(pr_files, row.repo, row.pr_number, row.head_sha, token)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        raise HTTPException(502, "GitHub has no such pull request any more" if code == 404 else
                            f"GitHub refused to list the changed files ({code})")
    except httpx.HTTPError:
        raise HTTPException(502, "Could not reach GitHub")
    data["version"] = SNAPSHOT_VERSION
    if data["same_commit"]:  # only the analysed commit is fixed; a PR that moved on may move again
        try:
            if saved:
                saved.data, saved.head_sha = json.dumps(data), row.head_sha
            else:
                db.add(PrFileSnapshot(assessment_id=row.id, head_sha=row.head_sha, data=json.dumps(data)))
            db.commit()
        except SQLAlchemyError as exc:  # two tabs saved it at once, or the database hiccuped: the answer is still good
            db.rollback()
            log.info("pr_file_snapshots: not saved for %s (%s)", row.id, type(exc).__name__)
    return {**data, "cached": False}


@router.get("/pull-requests/{assessment_id}/log")
def past_log(assessment_id: int = Path(ge=1, le=MAX_INT), user: User = allow("read"),
             db: Session = Depends(get_db)):
    """Every saved run of this pull request, newest first: from agent_steps (T-094), or from the trace log for runs
    from before agent_steps existed."""
    row = _own_row(db, user, assessment_id)
    steps = db.scalars(select(AgentStep).where(AgentStep.repo == row.repo, AgentStep.pr_number == row.pr_number)
                       .order_by(AgentStep.at.desc(), AgentStep.id.desc()).limit(LOG_STEPS)).all()[::-1]  # the newest
    if not steps:  # runs from before agent_steps existed (D-013: once a PR has saved steps, only those are shown)
        return {"runs": pr_log(row.repo, row.pr_number, describe)}
    return {"runs": group_runs([{"type": "agent", "repo": s.repo, "pr": s.pr_number, "run_id": s.run_id, "at": _iso(s.at),
                                 "event": s.event, "text": s.text, "level": s.level, "done": s.done, "stage": s.stage}
                                for s in steps])}


class AnalyseIn(BaseModel):
    pr_number: int = Field(strict=True, ge=1, le=10_000_000)  # strict: true and "4" are not pull request numbers


@router.get("/repo-pulls")
def repo_pull_list(branch: str | None = Query(None, max_length=255), limit: int = Query(repo_pulls.PAGE, ge=1, le=repo_pulls.MOST),
                   q: str = Query("", max_length=200), user: User = allow("read"),
                   db: Session = Depends(get_db)):
    """T-096: every saved pull request of the connected repository with its author, newest activity first. Reads the
    database only; `stale` tells the screen to ask for a refresh (POST /repo-pulls/sync) in the background.
    T-099: `branch` keeps only the pull requests coming from or going into that branch."""
    project = project_of(db, user)
    if not project:
        return {"listed_at": None, "stale": False, "branch": branch or None, "branches": [], "total": 0, "items": []}
    return JSONResponse(repo_pulls.rows_json(db, project, branch, limit, q))


@router.post("/repo-pulls/sync")
async def repo_pull_sync(request: Request, force: bool = Query(False), branch: str | None = Query(None, max_length=255),
                         limit: int = Query(repo_pulls.PAGE, ge=1, le=repo_pulls.MOST),
                         user: User = allow("read"),
                         db: Session = Depends(get_db)):
    """Reads GitHub's pull request list and saves it, unless the saved one is still fresh and no refresh was forced."""
    _check_origin(request)
    project = project_of(db, user)
    if not project:
        raise HTTPException(409, "Connect a repository first")
    if not force and not repo_pulls.is_stale(db, project):
        return JSONResponse(repo_pulls.rows_json(db, project, branch, limit))
    if force:
        if wait := forced_lists.retry_after(str(user.id)):
            raise HTTPException(429, f"Refreshed too often. Try again in {wait} seconds")
        forced_lists.fail(str(user.id))
    try:
        token = await run_in_threadpool(github_access_token, db, github_user(db, project, "list the pull requests"))
    except InvalidToken:
        raise HTTPException(409, "Your stored GitHub token could not be read. Link GitHub again")
    db.commit()
    step_aside(db)
    try:
        await run_in_threadpool(repo_pulls.sync, db, project, token)
    except httpx.HTTPStatusError as exc:
        db.rollback()
        raise HTTPException(502, f"GitHub refused to list the pull requests ({exc.response.status_code})")
    except httpx.HTTPError:
        db.rollback()
        raise HTTPException(502, "Could not reach GitHub")
    return JSONResponse(repo_pulls.rows_json(db, project, branch, limit))


# T-085: Re-Analyze is one request at a time per pull request (another tab or a double click gets a 409). A webhook
# run of the same pull request is not refused here; the board's button is off while one is live, and analyse_now's
# per-PR lock keeps the saves apart
# shortcut: kept in this server's memory, like the Run Now guard (D-022); move to the database with a second server
_analysing: set[tuple[int, int]] = set()


@router.post("/analyse")
async def analyse(body: AnalyseIn, request: Request, user: User = allow("test"),
                  db: Session = Depends(get_db)):
    """Scores a pull request now, instead of waiting for GitHub to deliver an event.

    This is how a tester re-runs the analysis after a failure, and how the flow is tested without
    a public tunnel. It answers with the analysis, or with 202 when the model chain takes longer
    than a request should (backend/long_jobs.py): GET /analyse then has the answer.
    """
    _check_origin(request)
    project = project_of(db, user)
    if not project:
        raise HTTPException(409, "Connect a repository first")
    try:
        token = await run_in_threadpool(github_access_token, db, github_user(db, project))
    except InvalidToken:
        raise HTTPException(409, "Your stored GitHub token could not be read. Link GitHub again")

    key = (project.id, body.pr_number)
    if key in _analysing:
        raise HTTPException(409, f"Pull request #{body.pr_number} is already being analysed. Wait for it to finish")
    spend(ai_work, project, "AI jobs")
    _analysing.add(key)
    db.commit()  # T-056: an analysis takes up to minutes, so it keeps neither a connection nor a slot
    step_aside(db)
    job = ("analyse", *key)
    long_jobs.start(job, _analyse(project, body.pr_number, token))
    return await long_jobs.result(job)


@router.get("/analyse")
async def analyse_answer(pr_number: int = Query(ge=1, le=MAX_INT), user: User = allow("read"), db: Session = Depends(get_db)):
    """The answer of an analysis started with POST /analyse that was still running then."""
    project = project_of(db, user)
    if not project:
        raise HTTPException(409, "Connect a repository first")
    db.commit()
    step_aside(db)
    return await long_jobs.result(("analyse", project.id, pr_number))


async def _analyse(project: Project, pr_number: int, token: str | None) -> dict:
    try:
        row_id = await analyse_now(project, pr_number, token)
    except AgentUnavailable as exc:
        raise HTTPException(503, str(exc))
    except ValueError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:
        log.exception("on-demand analysis of %s#%s failed", project.repo, pr_number)
        raise HTTPException(500, f"The analysis failed: {type(exc).__name__}")
    finally:
        _analysing.discard((project.id, pr_number))

    with SessionLocal() as db:
        row = db.get(RiskAssessment, row_id)
        if not row:
            raise HTTPException(500, "The analysis produced no result")
        return to_json(row)
