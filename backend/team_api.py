"""The workspace's people: who is in it, with which role, and the invitations. See access.py for what each role may do.

An invitation is for an email address. Only an account that confirmed that address can accept it, so the email itself
carries no secret: it asks the person to log in or sign up, and the dashboard shows the invitation there."""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .access import ROLES, allow, audit, membership, project_of, role_of, workspace_id
from .accounts import Throttle, email_problem, normalize_email
from .agent_db import _iso
from .auth import _check_origin, _field_error, account_json
from .db import AuditEntry, Invitation, Membership, Project, User, get_db, now
from .jira_board import withdraw_approval
from .mailer import send_email
from .settings import settings

router = APIRouter(prefix="/api/team")
INVITE_DAYS = 7
PEOPLE_MAX = 100
invites_by_user = Throttle(limit=20, window=60 * 60)  # nobody can use Verixa to fill inboxes
Role = Literal["viewer", "member", "admin"]           # the owner is whose workspace it is, never an assigned role
ID = Annotated[int, Path(ge=1, le=2**31 - 1)]  # not a shared default: FastAPI would give every route the first one's name


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _name(user: User | None) -> str:
    return account_json(user)["name"] if user else "Verixa user"


def _may_give(db: Session, user: User, role: str) -> None:
    """Nobody hands out or takes away a role as high as their own: an admin manages members and viewers only."""
    if ROLES.index(role) >= ROLES.index(role_of(db, user)):
        raise HTTPException(403, "Only the owner can do this")


def _mine(db: Session, user: User) -> list[Invitation]:
    """Invitations for this account. An email is only ever stored on an account once it was confirmed."""
    if not user.email:
        return []
    return [i for i in db.scalars(select(Invitation).where(Invitation.email == user.email)) if _aware(i.expires_at) > now()]


@router.get("")
def team(user: User = allow("read"), db: Session = Depends(get_db)):
    workspace, role = membership(db, user)
    people = db.execute(select(User, Membership.role).join(Membership, Membership.user_id == User.id)
                        .where(Membership.workspace_id == workspace).order_by(Membership.created_at)).all()
    owner = db.get(User, workspace)
    mine = _mine(db, user)
    hosts = {u.id: u for u in db.scalars(select(User).where(User.id.in_([i.workspace_id for i in mine])))} if mine else {}
    out = {
        "role": role, "workspace": {"id": workspace, "name": _name(owner)},
        "members": [{"id": u.id, "name": _name(u), "email": u.email, "role": r, "you": u.id == user.id}
                    for u, r in [(owner, "owner"), *((u, r) for u, r in people)] if u],
        "invitations": [], "received": [{"id": i.id, "workspace": _name(hosts.get(i.workspace_id)), "role": i.role}
                                        for i in mine],
    }
    if role in ("owner", "admin"):
        rows = db.scalars(select(Invitation).where(Invitation.workspace_id == workspace).order_by(Invitation.id))
        out["invitations"] = [{"id": i.id, "email": i.email, "role": i.role, "expired": _aware(i.expires_at) <= now()} for i in rows]
    return out


class InviteIn(BaseModel):
    email: str = Field("", max_length=500)
    role: Role


@router.post("/invitations", status_code=201)
def invite(body: InviteIn, request: Request, background: BackgroundTasks, user: User = allow("team"), db: Session = Depends(get_db)):
    _check_origin(request)
    _may_give(db, user, body.role)
    email = normalize_email(body.email)
    if problem := email_problem(email):
        raise _field_error("email", problem)
    if wait := invites_by_user.retry_after(str(user.id)):
        raise HTTPException(429, f"Too many invitations. Try again in {max(1, wait // 60)} minutes", headers={"Retry-After": str(wait)})
    workspace = workspace_id(db, user)
    known = db.scalar(select(User).where(User.email == email))
    if known and membership(db, known)[0] == workspace:
        raise _field_error("email", "This person is already in the workspace")
    people = db.scalar(select(func.count()).select_from(Membership).where(Membership.workspace_id == workspace)) or 0
    waiting = db.scalar(select(func.count()).select_from(Invitation).where(Invitation.workspace_id == workspace)) or 0
    if people + waiting >= PEOPLE_MAX:
        raise HTTPException(409, f"A workspace holds at most {PEOPLE_MAX} people and invitations")
    row = db.scalar(select(Invitation).where(Invitation.workspace_id == workspace, Invitation.email == email)) \
        or Invitation(workspace_id=workspace, email=email)
    if row.id:
        _may_give(db, user, row.role)  # an admin cannot turn the owner's invitation of an admin into less
    row.role, row.invited_by, row.expires_at = body.role, user.id, now() + timedelta(days=INVITE_DAYS)
    db.add(row)
    invites_by_user.fail(str(user.id))
    audit(db, request, "team.invited", user, f"{email} as {body.role}")
    try:
        db.commit()
    except IntegrityError:  # two admins invited the same address at the same moment
        db.rollback()
        raise HTTPException(409, "This person was just invited")
    name = _name(db.get(User, workspace))
    background.add_task(send_email, email, f"{name} invited you to Verixa",
                        f"Hello,\n\n{_name(user)} invited you to the workspace of {name} on Verixa, as {body.role}.\n\n"
                        f"Log in or sign up with this email address, then open Profile to accept:\n{settings.public_url}/login\n\n"
                        f"The invitation ends in {INVITE_DAYS} days. If you did not expect it, you can ignore this email.\n")
    return {"id": row.id, "email": email, "role": row.role, "expired": False}


@router.delete("/invitations/{invitation_id}", status_code=204)
def withdraw(request: Request, invitation_id: ID, user: User = allow("team"), db: Session = Depends(get_db)):
    _check_origin(request)
    row = db.get(Invitation, invitation_id)
    if not row or row.workspace_id != workspace_id(db, user):
        raise HTTPException(404, "No such invitation")
    _may_give(db, user, row.role)
    db.delete(row)
    audit(db, request, "team.invitation_withdrawn", user, row.email)
    db.commit()
    return Response(status_code=204)


@router.post("/invitations/{invitation_id}/{answer}")
def respond(request: Request, answer: Literal["accept", "decline"], invitation_id: ID,
            user: User = allow("self"), db: Session = Depends(get_db)):
    _check_origin(request)
    row = next((i for i in _mine(db, user) if i.id == invitation_id), None)
    if not row:
        raise HTTPException(404, "No such invitation")
    if answer == "accept":
        workspace, role = membership(db, user)
        if role != "owner":
            raise HTTPException(409, "You are already in another workspace. Leave it first")
        if project_of(db, user):
            raise HTTPException(409, "Your own workspace has a connected repository. Disconnect it first")
        if db.scalar(select(func.count()).select_from(Membership).where(Membership.workspace_id == workspace)):
            raise HTTPException(409, "Other people are in your own workspace. Remove them first")
        db.add(Membership(user_id=user.id, workspace_id=row.workspace_id, role=row.role))
        db.execute(delete(Invitation).where(Invitation.workspace_id == workspace))  # nobody joins a workspace its owner has left
    db.delete(row)
    audit(db, request, "team.joined" if answer == "accept" else "team.declined", user, f"as {row.role}", row.workspace_id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "You are already in a workspace")
    db.info.pop("membership", None)
    return team(user, db)


def _member(db: Session, user: User, user_id: int) -> Membership:
    row = db.get(Membership, user_id, with_for_update=True)
    if not row or row.workspace_id != workspace_id(db, user):  # the owner has no row, so nobody can demote or remove them
        raise HTTPException(404, "No such person in this workspace")
    return row


def _stop_using_links(db: Session, user_id: int, workspace: int) -> None:
    """Someone who is out takes their GitHub and Jira links with them: the project falls back to the owner's."""
    db.execute(update(Project).where(Project.user_id == workspace, Project.connected_by == user_id).values(connected_by=None))
    withdraw_approval(db, user_id)


class RoleIn(BaseModel):
    role: Role


@router.post("/members/{user_id}/role")
def change_role(body: RoleIn, request: Request, user_id: ID, user: User = allow("team"), db: Session = Depends(get_db)):
    _check_origin(request)
    row = _member(db, user, user_id)
    _may_give(db, user, row.role)
    _may_give(db, user, body.role)
    audit(db, request, "team.role_changed", user, f"user {user_id}: {row.role} to {body.role}")
    row.role = body.role
    if body.role != "admin":
        withdraw_approval(db, user_id)
    db.commit()
    return {"id": user_id, "role": body.role}


@router.delete("/members/{user_id}", status_code=204)
def remove(request: Request, user_id: ID, user: User = allow("team"), db: Session = Depends(get_db)):
    _check_origin(request)
    row = _member(db, user, user_id)
    _may_give(db, user, row.role)
    _stop_using_links(db, user_id, row.workspace_id)
    db.delete(row)
    audit(db, request, "team.removed", user, f"user {user_id}")
    db.commit()
    return Response(status_code=204)


@router.post("/leave", status_code=204)
def leave(request: Request, user: User = allow("self"), db: Session = Depends(get_db)):
    _check_origin(request)
    if role_of(db, user) == "owner":
        raise HTTPException(409, "This is your own workspace")
    audit(db, request, "team.left", user)
    _stop_using_links(db, user.id, workspace_id(db, user))
    db.execute(delete(Membership).where(Membership.user_id == user.id))
    db.commit()
    return Response(status_code=204)


@router.get("/audit")
def audit_log(before: int | None = Query(None, ge=1), limit: int = Query(50, ge=1, le=200),
              user: User = allow("team"), db: Session = Depends(get_db)):
    """The workspace's audit log, newest first. `next` is the `before` of the next page, or None at the end."""
    q = select(AuditEntry).where(AuditEntry.workspace_id == workspace_id(db, user))
    if before:
        q = q.where(AuditEntry.id < before)
    rows = db.scalars(q.order_by(AuditEntry.id.desc()).limit(limit + 1)).all()
    names = {u.id: _name(u) for u in db.scalars(select(User).where(User.id.in_({r.user_id for r in rows if r.user_id})))}
    return {"items": [{"id": r.id, "at": _iso(r.at), "action": r.action, "who": names.get(r.user_id or 0, "Deleted account" if r.user_id else None),
                       "target": r.target, "ip": r.ip} for r in rows[:limit]],
            "next": rows[limit - 1].id if len(rows) > limit else None}
