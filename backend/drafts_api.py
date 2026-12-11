"""T-048 `/api/drafts`: the tests the Test Agent drafted for a pull request's coverage gaps."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_db import RiskAssessment, TestDraft
from .api import current_user, project_of
from .auth import _check_origin
from .db import User, get_db
from . import draft_service

router = APIRouter(prefix="/api/drafts")
DRAFTING: set[tuple[int, int]] = set()  # (project_id, pr_number) being drafted in this process
FINISHED = ("scored", "needs_human_review")


class DraftIn(BaseModel):
    pr_number: int = Field(strict=True, ge=1, le=10_000_000)


@router.get("")
def drafts(pr_number: int = Query(ge=1, le=10_000_000), user: User = Depends(current_user), db: Session = Depends(get_db)):
    """This pull request's drafts, newest first: pending ones wait for gate 2."""
    project = project_of(db, user)
    if not project:
        return {"items": []}
    rows = db.scalars(select(TestDraft).where(TestDraft.project_id == project.id, TestDraft.repo == project.repo,
                                              TestDraft.pr_number == pr_number)
                      .order_by(TestDraft.created_at.desc(), TestDraft.id.desc()).limit(50)).all()
    return {"items": [draft_service.to_json(r) for r in rows]}


@router.post("")
async def draft_now(body: DraftIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Drafts a test for every coverage gap of the newest analysis. Replaces this pull request's pending drafts."""
    _check_origin(request)
    project = project_of(db, user)
    if not project:
        raise HTTPException(409, "Connect a repository first")
    analysis = db.scalar(select(RiskAssessment).where(
        RiskAssessment.project_id == project.id, RiskAssessment.repo == project.repo,
        RiskAssessment.pr_number == body.pr_number).order_by(RiskAssessment.created_at.desc(), RiskAssessment.id.desc()))
    if not analysis or analysis.state not in FINISHED:
        raise HTTPException(409, "This pull request has no finished analysis yet, so there are no gaps to draft for")
    key = (project.id, body.pr_number)
    if key in DRAFTING:
        raise HTTPException(409, "Tests are already being drafted for this pull request")
    DRAFTING.add(key)
    try:
        report, rows = await draft_service.draft_pr(project.id, project.repo, body.pr_number)
    finally:
        DRAFTING.discard(key)
    return {"gaps": report.model_dump(mode="json"), "items": [draft_service.to_json(r) for r in rows]}
