"""Who may do what. A workspace is one company on Verixa: its owner's account, and the people the owner let in.

    owner   everything, including who is an admin
    admin   connects GitHub and Jira, invites and removes people, reads the audit log
    member  analyses pull requests, edits the Test Library, presses Run Now, decides drafts and tickets
    viewer  looks

Denied unless allowed: every /api route names the permission it needs with allow(...), and check_routes() stops the server
from starting when one does not. Data is always read through project_of(), the project of the person's own workspace, so
an ID from another company is a 404.

An account that was never invited anywhere has no row in memberships: it is the owner of its own workspace.
"""
from collections.abc import Iterator
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import Throttle
from .auth import _client_ip, signed_in_user
from .db import AuditEntry, Membership, Project, User, get_db
from .settings import settings

ROLES = ("viewer", "member", "admin", "owner")
NEEDS = {"self": "viewer", "read": "viewer", "test": "member", "connect": "admin", "team": "admin", "own": "owner"}
# Open on purpose: /api/session says who is signed in, if anybody. Everything outside /api/ is a page, the sign in itself,
# the health check, or GitHub's webhook, which proves itself with a signature.
OPEN = {"/api/session"}


ai_work = Throttle(limit=settings.ai_per_hour, window=60 * 60)
test_runs = Throttle(limit=settings.test_runs_per_hour, window=60 * 60)


def spend(limit: Throttle, project: Project, what: str) -> None:
    """Counts one costly start for the whole workspace, or answers 429. Called last, so a refused request costs nothing."""
    key = str(project.user_id)
    if wait := limit.retry_after(key):
        minutes = -(-wait // 60)
        raise HTTPException(429, f"Your workspace has started {limit.limit} {what} in the last hour. "
                                 f"Try again in {minutes} minute{'' if minutes == 1 else 's'}", headers={"Retry-After": str(wait)})
    limit.fail(key)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """401 always means the session is gone, so the dashboard knows to send the person to log in."""
    user = signed_in_user(request, db)
    if not user:
        raise HTTPException(401, "Sign in first")
    return user


def membership(db: Session, user: User) -> tuple[int, str]:
    """(workspace id, role). The workspace id is its owner's user id. Read once per request."""
    known: dict[int, tuple[int, str]] = db.info.setdefault("membership", {})
    if user.id not in known:
        row = db.get(Membership, user.id)
        known[user.id] = (row.workspace_id, row.role) if row else (user.id, "owner")
    return known[user.id]


def workspace_id(db: Session, user: User) -> int:
    return membership(db, user)[0]


def role_of(db: Session, user: User) -> str:
    return membership(db, user)[1]


def may(db: Session, user: User, permission: str) -> bool:
    role = role_of(db, user)
    return role in ROLES and ROLES.index(role) >= ROLES.index(NEEDS[permission])


def allow(permission: str) -> Any:
    """The route's permission, as a dependency that gives the signed in user or answers 403."""
    NEEDS[permission]  # a misspelled permission fails when the server starts, not at the first request

    def check(user: User = Depends(current_user), db: Session = Depends(get_db)) -> User:
        if not may(db, user, permission):
            raise HTTPException(403, f"Your role here is {role_of(db, user)}. Ask the workspace's owner or an admin to do this")
        return user
    check.permission = permission  # type: ignore[attr-defined]
    return Depends(check)


def api_routes(app: FastAPI) -> Iterator[tuple[str, str, str | None]]:
    """(method, path, permission) of every /api route that is not open. FastAPI keeps the routes of an included router
    inside that router, so app.routes alone does not show them."""
    for found in iter_route_contexts(app.routes):
        route, path = found.original_route, found.path or ""
        if isinstance(route, APIRoute) and path.startswith("/api/") and path not in OPEN:
            calls = [d.call for d in route.dependant.dependencies]
            permission = next((getattr(c, "permission") for c in calls if hasattr(c, "permission")), None)
            for method in sorted(route.methods or ()):
                yield method, path, permission


def check_routes(app: FastAPI) -> None:
    """Deny by default: a new /api route without a permission stops the server instead of being open to everyone."""
    for method, path, permission in api_routes(app):
        if permission is None:
            raise RuntimeError(f"{method} {path} does not say who may use it. Add allow(...)")


def project_of(db: Session, user: User, lock: bool = False) -> Project | None:
    q = select(Project).where(Project.user_id == workspace_id(db, user))
    return db.scalar(q.with_for_update() if lock else q)


def connector(db: Session, project: Project) -> User | None:
    """Whose GitHub and Jira links the project works with: the person who connected it, or the workspace's owner."""
    return (db.get(User, project.connected_by) if project.connected_by else None) or db.get(User, project.user_id)


def github_user(db: Session, project: Project, what: str = "read the pull request") -> User:
    user = connector(db, project)
    if not user or not user.github_token:
        raise HTTPException(409, f"Link GitHub first, so Verixa can {what}")
    return user


def audit(db: Session, request: Request | None, action: str, user: User | None = None, target: str = "",
          workspace: int | None = None) -> None:
    """Adds one line to the audit log. The caller commits, so the line and the change it describes land together."""
    db.add(AuditEntry(action=action, user_id=user.id if user else None, target=target[:300],
                      workspace_id=workspace or (workspace_id(db, user) if user else None),
                      ip=_client_ip(request)[:64] if request else None,
                      request_id=getattr(request.state, "request_id", None) if request else None))
