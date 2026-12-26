"""T-067 Verixa comments its risk analysis under the pull request on GitHub, as an option of the project.

    POST /api/github/pr-comments   {on}   switches it on or off (off by default)

When it is on, each finished analysis writes one comment under the pull request: the risk label, the reasoning, the test
areas and a link to Verixa. A later analysis of the same pull request edits that comment instead of adding another, so a
busy pull request gets one comment, not one per push. The comment is written as the account that connected the
repository, with the token Verixa already holds (the `repo` scope covers it). Secrets are hidden first. Never raises:
a comment that could not be written costs the analysis nothing.
"""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agents.redact import redact
from agents.trace import trace

from .access import allow, audit, connector, project_of
from .agent_db import RiskAssessment
from .auth import _check_origin
from .db import Project, SessionLocal, User, get_db
from .integrations import _call, github_access_token
from .settings import settings

log = logging.getLogger("verixa.github")
router = APIRouter(prefix="/api/github")
API = "https://api.github.com"
MARK = "<!-- verixa:risk -->"  # finds Verixa's own comment again among the others


class SwitchIn(BaseModel):
    on: bool


@router.post("/pr-comments")
def switch(body: SwitchIn, request: Request, user: User = allow("connect"), db: Session = Depends(get_db)):
    _check_origin(request)
    project = project_of(db, user)
    if not project:
        raise HTTPException(409, "Connect a repository first")
    project.pr_comments = body.on
    audit(db, request, "project.pr_comments_on" if body.on else "project.pr_comments_off", user, project.repo)
    db.commit()
    return {"pr_comments": project.pr_comments}


def body_of(row: RiskAssessment) -> str:
    areas = [a for a in json.loads(row.test_areas or "[]") if isinstance(a, str)][:8]
    lines = [MARK, f"### Verixa risk: **{row.risk_label or 'not scored'}**" + (f" (score {row.score})" if row.score is not None else "")]
    if row.state == "needs_human_review":
        lines.append("_The agents did not agree on an explanation, so a person should look at this one._")
    if row.reasoning:
        lines += ["", row.reasoning]
    if row.concern:
        lines += ["", f"**Concern:** {row.concern}"]
    if areas:
        lines += ["", "**What to test:**", *(f"- {a}" for a in areas)]
    lines += ["", f"Commit `{(row.head_sha or '')[:7]}` · [Open in Verixa]({settings.public_url}/verixa_prototype.html#risk) · "
                  "nothing runs until someone presses Run Now there."]
    return redact("\n".join(lines))[0][:60000]  # GitHub refuses a comment over 65536 characters


def _own_comment(where: str, headers: dict, login: str | None) -> dict | None:
    """Verixa's comment. GitHub lists the oldest first and has no other order here, so every page is read, up to 1000 comments.
    Anyone can copy the hidden marker, so the comment must also be written by the account Verixa writes as."""
    for page in range(1, 11):
        listed = _call("GET", where, headers=headers, params={"per_page": 100, "page": page})
        if listed.status_code != 200:  # not knowing is no reason to write a second comment
            raise HTTPException(502, f"GitHub answered {listed.status_code} to listing the comments")
        comments = listed.json()
        for c in comments:
            if MARK in (c.get("body") or "") and (c.get("user") or {}).get("login") == login:
                return c
        if len(comments) < 100:
            break
    return None


def post_risk(row_id: int) -> str | None:
    """Writes or edits the risk comment of one analysis. Returns "created", "edited" or None (off, or it did not work)."""
    try:
        with SessionLocal() as db:
            row = db.get(RiskAssessment, row_id)
            project = db.get(Project, row.project_id) if row else None
            if not row or not project or not project.pr_comments or row.state not in ("scored", "needs_human_review"):
                return None
            owner = connector(db, project)
            if not owner or not owner.github_token:
                return None
            headers = {"Authorization": f"Bearer {github_access_token(db, owner)}", "Accept": "application/vnd.github+json"}
            where = f"{API}/repos/{project.repo}/issues/{row.pr_number}/comments"
            text, login = body_of(row), owner.github_login
        mine = _own_comment(where, headers, login)
        if mine:
            r = _call("PATCH", f"{API}/repos/{project.repo}/issues/comments/{mine['id']}", headers=headers, json={"body": text})
        else:
            r = _call("POST", where, headers=headers, json={"body": text})
        if r.status_code not in (200, 201):
            log.warning("GitHub refused the risk comment on %s#%s: %s", project.repo, row.pr_number, r.status_code)
            return None
        done = "edited" if mine else "created"
        trace("github.pr_comment", f"{project.repo}#{row.pr_number}", row_id=row_id, action=done)
        return done
    except Exception as exc:  # never costs the analysis anything
        log.warning("no risk comment for row %s: %s", row_id, getattr(exc, "detail", type(exc).__name__))
        return None
