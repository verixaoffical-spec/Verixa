"""T-072 `/api/tickets`: the Report Agent's ticket drafts, one per real bug, waiting for gate 3 (T-074)."""
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_db import Ticket, TestRun
from .api import current_user, project_of
from .auth import _check_origin
from .db import User, get_db
from . import ticket_service

router = APIRouter(prefix="/api/tickets")
DRAFTING: set[str] = set()  # run ids being drafted in this process


class RedraftIn(BaseModel):
    run_id: str = Field(min_length=1, max_length=64)


@router.get("")
def tickets(pr_number: int | None = Query(None, ge=1, le=10_000_000), user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    """The account's ticket drafts, of one pull request or the whole repository, newest first."""
    project = project_of(db, user)
    if not project:
        return {"items": []}
    q = (select(Ticket, TestRun.run_id).join(TestRun, Ticket.run_id == TestRun.id)
         .where(Ticket.project_id == project.id, Ticket.repo == project.repo))
    if pr_number is not None:
        q = q.where(Ticket.pr_number == pr_number)
    rows = db.execute(q.order_by(Ticket.created_at.desc(), Ticket.id.desc()).limit(100)).all()
    return {"items": [ticket_service.to_json(t, run_id) for t, run_id in rows]}


@router.post("/draft")
async def redraft(body: RedraftIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Drafts the tickets of one of the account's saved runs again (tickets still in draft are replaced)."""
    _check_origin(request)
    project = project_of(db, user)
    run = db.scalar(select(TestRun).where(TestRun.run_id == body.run_id))
    if not project or not run or run.project_id != project.id:
        raise HTTPException(404, "No such run")
    if body.run_id in DRAFTING:
        raise HTTPException(409, "The tickets of this run are already being drafted")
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
def ticket(ticket_id: int = Path(ge=1, le=2**31 - 1), user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = own_ticket(db, user, ticket_id)
    run_id = db.scalar(select(TestRun.run_id).where(TestRun.id == row.run_id))
    return ticket_service.to_json(row, run_id)
