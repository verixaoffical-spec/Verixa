"""T-072 `/api/tickets`: the Report Agent's ticket drafts, one per real bug, waiting for gate 3.
T-074 gate 3: nothing is filed in Jira until a person approves the ticket here.

    POST /api/tickets/{id}/approve  {title?, summary?}  the approval is written first (approvals, gate "ticket"), then
                                                        the ticket is filed through T-073 (jira_filing.file_approved:
                                                        the account's Atlassian link, else the .env fallback) and the
                                                        Jira key stored. When Jira refuses or cannot be reached the
                                                        approval stands, the error is kept and shown, and
    POST /api/tickets/{id}/file                          files it again (only an approved, unfiled ticket).
    POST /api/tickets/{id}/reject   {note}               recorded with the reason; nothing is filed.
A person may correct the title and summary before approving; secrets are hidden again in what they wrote.
"""
import json
from contextlib import contextmanager
from datetime import datetime, timezone

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from agents.redact import redact
from agents.trace import trace

from .agent_db import Approval, RiskAssessment, Ticket, TestRun
from .access import ai_work, allow, audit, connector, github_user, project_of, spend
from .auth import _check_origin
from .db import SessionLocal, User, get_db, step_aside
from .integrations import github_access_token
from .memory import remember, similar
from . import jira_board, jira_filing, long_jobs, ticket_service

router = APIRouter(prefix="/api/tickets")
DRAFTING: set[str] = set()  # run ids being drafted in this process
EXTRAS = ("seen_before", "fix")  # saved with the draft (T-100, T-110), not part of TicketDraft
FILING: set[int] = set()     # ticket ids being approved or filed in this process: a double click files once


class RedraftIn(BaseModel):
    run_id: str = Field(min_length=1, max_length=64)


@router.get("")
def tickets(pr_number: int | None = Query(None, ge=1, le=10_000_000), limit: int = Query(100, ge=1, le=1000), user: User = allow("read"),
            db: Session = Depends(get_db)):
    """The account's ticket drafts, of one pull request or the whole repository, newest first."""
    project = project_of(db, user)
    if not project:
        return {"items": [], "total": 0}
    q = (select(Ticket, TestRun.run_id).join(TestRun, Ticket.run_id == TestRun.id)
         .where(Ticket.project_id == project.id, Ticket.repo == project.repo))
    if pr_number is not None:
        q = q.where(Ticket.pr_number == pr_number)
    rows = db.execute(q.order_by(Ticket.created_at.desc(), Ticket.id.desc()).limit(limit)).all()
    return {"items": [ticket_service.to_json(t, run_id) for t, run_id in rows], "total": db.scalar(select(func.count()).select_from(q.subquery()))}


@router.post("/draft")
async def redraft(body: RedraftIn, request: Request, user: User = allow("test"), db: Session = Depends(get_db)):
    """Drafts the tickets of one of the account's saved runs again (tickets still in draft are replaced)."""
    _check_origin(request)
    project = project_of(db, user)
    run = db.scalar(select(TestRun).where(TestRun.run_id == body.run_id))
    if not project or not run or run.project_id != project.id:
        raise HTTPException(404, "No such run")
    if body.run_id in DRAFTING:
        raise HTTPException(409, "The tickets of this run are already being drafted")
    spend(ai_work, project, "AI jobs")
    DRAFTING.add(body.run_id)
    try:
        rows = await ticket_service.draft_run(body.run_id)
    finally:
        DRAFTING.discard(body.run_id)
    return {"items": [ticket_service.to_json(r, body.run_id) for r in rows]}


def own_ticket(db: Session, user: User, ticket_id: int) -> Ticket:
    project = project_of(db, user)
    row = db.get(Ticket, ticket_id)
    if not project or not row or row.project_id != project.id or row.repo != project.repo:
        raise HTTPException(404, "No such ticket")
    return row


@router.get("/{ticket_id}")
def ticket(ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = allow("read"), db: Session = Depends(get_db)):
    row = own_ticket(db, user, ticket_id)
    run_id = db.scalar(select(TestRun.run_id).where(TestRun.id == row.run_id))
    return ticket_service.to_json(row, run_id)


class ApproveIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    summary: str | None = Field(default=None, min_length=1, max_length=300)


class RejectIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


def file_ticket(db: Session, user: User, row: Ticket, approval: Approval) -> None:
    """Files the approved ticket and stores the key, or keeps Jira's refusal on the ticket. Never raises for Jira."""
    from agents.ticket import TicketDraft, description
    project = project_of(db, user)
    data = json.loads(row.draft)
    t = TicketDraft.model_validate({k: v for k, v in data.items() if k not in EXTRAS})
    fix = data.get("fix")  # T-110: the person approved the ticket with this suggestion on it
    text = description(t) + (f"\n\nSuggested fix (by Verixa, not applied; review before use):\n{fix['explanation']}\n```\n{fix['diff']}\n```"
                             if fix else "")
    try:
        issue = jira_filing.JiraIssue(project_key=project.jira_key if project else "", summary=t.title,
                                      description=text, labels=t.labels)
        filed = jira_filing.file_approved(approval, issue, jira_filing.filer_for(db, connector(db, project) if project else None))
    except (jira_filing.JiraError, ValueError, httpx.HTTPError) as exc:  # ValueError: a key Jira would refuse anyway
        reason = str(exc) if not isinstance(exc, httpx.HTTPError) else f"could not reach Atlassian ({type(exc).__name__})"
        row.note = redact(f"Approved, but not filed: {reason}")[0][:1000]
        trace("gate.ticket_filing_failed", f"{row.repo}#{row.pr_number}", ticket_id=row.id, error=row.note)
    else:
        row.state, row.jira_key, row.jira_url, row.filed_by = "filed", filed.key, filed.url, filed.filed_by
        row.filed_at, row.note = datetime.now(timezone.utc), None
        trace("gate.ticket_filed", f"{row.repo}#{row.pr_number}", ticket_id=row.id, jira_key=filed.key)
        if project:  # T-068: on the Jira Board where new work starts, with what the failing page looked like
            if owner := connector(db, project):  # with the link that filed it, not the approver's own
                jira_board.place(db, owner, project, filed.key)
                jira_board.attach_screenshot(db, owner, filed.key, row)


def _locked(db: Session, row: Ticket) -> Ticket:
    """Reads the ticket again and holds its row until the next commit. FILING stops a double click in this process; this
    stops a second server from approving or filing the same ticket at once (PostgreSQL; SQLite has one writer anyway)."""
    db.refresh(row, with_for_update=True)
    return row


@contextmanager
def _one_at_a_time(ticket_id: int):
    if ticket_id in FILING:
        raise HTTPException(409, "This ticket is already being filed")
    FILING.add(ticket_id)
    try:
        yield
    finally:
        FILING.discard(ticket_id)


def _response(db: Session, row: Ticket) -> dict:
    db.refresh(row)
    run_id = db.scalar(select(TestRun.run_id).where(TestRun.id == row.run_id))
    return ticket_service.to_json(row, run_id)


@router.post("/{ticket_id}/approve")
def approve(body: ApproveIn, request: Request, ticket_id: int = Path(ge=1, le=2**31 - 1),
            user: User = allow("test"), db: Session = Depends(get_db)):
    _check_origin(request)
    with _one_at_a_time(ticket_id):
        return _approve(body, request, user, db, ticket_id)


def _approve(body: ApproveIn, request: Request, user: User, db: Session, ticket_id: int) -> dict:
    row = _locked(db, own_ticket(db, user, ticket_id))
    if row.state != "draft":
        raise HTTPException(409, f"This ticket was already {row.state}")
    if body.title is not None or body.summary is not None:  # the person's correction, cleaned like everything else
        data = json.loads(row.draft)
        if body.title is not None:
            data["title"] = " ".join(redact(body.title)[0].split())[:120]
        if body.summary is not None:
            data["summary"] = " ".join(redact(body.summary)[0].split())[:300]
        row.draft, row.title = json.dumps(data), data["title"][:255]
    when = datetime.now(timezone.utc)
    approval = Approval(project_id=row.project_id, repo=row.repo, pr_number=row.pr_number or 0, head_sha=row.head_sha,
                        gate="ticket", approved_by=user.id, state="approved", note=f"ticket {row.id}: {row.title}"[:1000],
                        finished_at=when)
    db.add(approval)
    audit(db, request, "ticket.approved", user, row.title)
    db.flush()
    row.state, row.approval_id, row.decided_by, row.decided_at = "approved", approval.id, user.id, when
    _remember(db, row, "real_bug", "approved", user.id)
    db.commit()  # the approval is on record before anything leaves Verixa
    trace("gate.ticket_approved", f"{row.repo}#{row.pr_number}", ticket_id=row.id, approval_id=approval.id)
    if _locked(db, row).state == "approved" and not row.jira_key:  # "File again" on another server may have filed it
        file_ticket(db, user, row, approval)
    db.commit()
    return _response(db, row)


def _remember(db: Session, row: Ticket, kind: str, decision: str, user_id: int) -> None:
    """T-100: the person's decision goes to QA Memory with the module the pull request's analysis named."""
    module = db.scalar(select(RiskAssessment.module).where(
        RiskAssessment.project_id == row.project_id, RiskAssessment.pr_number == row.pr_number)
        .order_by(RiskAssessment.id.desc()).limit(1))
    data = json.loads(row.draft)
    why = f"\nNot a bug: {row.note}" if kind == "not_a_bug" and row.note else ""
    remember(db, row.project_id, row.repo, kind, f"{row.title}\n{data.get('summary', '')}{why}", module=module,
             pr_number=row.pr_number, decision=decision, user_id=user_id)


@router.post("/{ticket_id}/fix")
async def suggest_fix(request: Request, ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = allow("test"),
                      db: Session = Depends(get_db)):
    """T-110: a suggested code fix for this draft's bug, from the pull request's changed code and similar earlier bugs.
    Saved on the draft and shown to the person; filed in Jira only if they approve the ticket with it. Never applied."""
    _check_origin(request)
    row = own_ticket(db, user, ticket_id)
    if row.state != "draft" or not row.pr_number:
        raise HTTPException(409, "Only a draft ticket of a pull request can get a suggested fix")
    project = project_of(db, user)
    assert project  # own_ticket found the row through it
    job = ("fix", project.id, row.id)
    if long_jobs._jobs.get(job) and not long_jobs._jobs[job].done():
        return await long_jobs.result(job)  # already being suggested: wait for that one
    try:
        token = await run_in_threadpool(github_access_token, db, github_user(db, project))
    except InvalidToken:
        raise HTTPException(409, "Your stored GitHub token could not be read. Link GitHub again")
    spend(ai_work, project, "AI jobs")
    data = json.loads(row.draft)
    error = "\n".join([data.get("actual") or ""] + [e["text"] for e in data.get("evidence", [])[:12]])
    past = [m["text"] for m in similar(db, project.id, f"{row.title}\n{data.get('summary', '')}", kinds=("real_bug",))]
    db.commit()  # the models take a while, so this keeps neither a connection nor a slot
    step_aside(db)
    long_jobs.start(job, _fix(row.id, row.repo, row.pr_number, token, row.title, error, past))
    return await long_jobs.result(job)


@router.get("/{ticket_id}/fix")
async def fix_answer(ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = allow("read"), db: Session = Depends(get_db)):
    """The answer of a suggestion started with POST that was still running then."""
    row = own_ticket(db, user, ticket_id)
    db.commit()
    step_aside(db)
    return await long_jobs.result(("fix", row.project_id, ticket_id))


async def _fix(ticket_id: int, repo: str, pr_number: int, token: str | None, title: str, error: str, past: list[str]) -> dict:
    from agents.fix import suggest
    from agents.github_client import fetch_pr
    try:
        _, files = await run_in_threadpool(fetch_pr, repo, pr_number, token)
    except httpx.HTTPError:
        raise HTTPException(502, "The changed code could not be read from GitHub, so no fix can be suggested")
    files = [f for f in files if f.get("patch")][:20]
    if not files:
        raise HTTPException(409, "This pull request has no readable code changes to base a fix on")
    fix, problems = await suggest(title, error, files, past)
    if fix is None:  # the ticket draft goes on without a fix
        raise HTTPException(502, "No usable fix could be produced. The ticket draft is not affected. " + "; ".join(problems)[:300])
    with SessionLocal() as db:
        row = db.get(Ticket, ticket_id)
        if row is None or row.state != "draft":
            raise HTTPException(409, "The ticket was decided while the fix was being written")
        row.draft = json.dumps(json.loads(row.draft) | {"fix": fix})
        db.commit()
        trace("report.fix_suggested", f"{repo}#{pr_number}", ticket_id=ticket_id, model=fix["model"])
        return _response(db, row)


@router.post("/{ticket_id}/fix/discard")
def discard_fix(request: Request, ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = allow("test"),
                db: Session = Depends(get_db)):
    _check_origin(request)
    row = own_ticket(db, user, ticket_id)
    if row.state != "draft":
        raise HTTPException(409, f"This ticket was already {row.state}")
    data = json.loads(row.draft)
    data.pop("fix", None)
    row.draft = json.dumps(data)
    db.commit()
    return _response(db, row)


@router.post("/{ticket_id}/file")
def file_again(request: Request, ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = allow("test"),
               db: Session = Depends(get_db)):
    _check_origin(request)
    with _one_at_a_time(ticket_id):
        row = _locked(db, own_ticket(db, user, ticket_id))
        approval = db.get(Approval, row.approval_id) if row.approval_id else None
        if row.state != "approved" or approval is None:
            raise HTTPException(409, "Only an approved ticket that is not filed yet can be filed" if row.state != "filed"
                                else f"This ticket is already filed as {row.jira_key}")
        file_ticket(db, user, row, approval)
        db.commit()
        return _response(db, row)


@router.post("/{ticket_id}/reject")
def reject(body: RejectIn, request: Request, ticket_id: int = Path(ge=1, le=2**31 - 1),
           user: User = allow("test"), db: Session = Depends(get_db)):
    _check_origin(request)
    row = own_ticket(db, user, ticket_id)
    if row.state != "draft":
        raise HTTPException(409, f"This ticket was already {row.state}")
    when = datetime.now(timezone.utc)
    note = " ".join(redact(body.note)[0].split())[:1000]
    approval = Approval(project_id=row.project_id, repo=row.repo, pr_number=row.pr_number or 0, head_sha=row.head_sha,
                        gate="ticket", approved_by=user.id, state="rejected", note=f"ticket {row.id}: {note}"[:1000],
                        finished_at=when)
    db.add(approval)
    db.flush()
    row.state, row.note, row.approval_id, row.decided_by, row.decided_at = "rejected", note, approval.id, user.id, when
    _remember(db, row, "not_a_bug", "rejected", user.id)
    db.commit()
    trace("gate.ticket_rejected", f"{row.repo}#{row.pr_number}", ticket_id=row.id)
    return _response(db, row)
