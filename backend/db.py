import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from starlette.concurrency import run_in_threadpool

from . import capacity
from .settings import settings

# T-056: enough connections for the requests that hold a slot (get_db) and a few more for background work. They are
# replaced after 4 minutes, before a database that sleeps when idle (Neon) drops them.
_pool: dict[str, Any] = {} if ":memory:" in settings.database_url else {
    "pool_size": settings.db_connections // 2, "max_overflow": settings.db_connections - settings.db_connections // 2,
    "pool_timeout": 15, "pool_recycle": 240}
engine = create_engine(settings.database_url, pool_pre_ping=True, **_pool)
if engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:"):
    Path(engine.url.database or "").parent.mkdir(parents=True, exist_ok=True)  # SQLite does not make the folder itself
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    """A Verixa account. It starts with an email and password, or with GitHub, and links the other later."""
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String(254), unique=True)  # stored lowercase
    name: Mapped[str | None] = mapped_column(String(80))
    password_hash: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=now)
    github_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    github_login: Mapped[str | None] = mapped_column(String(100))
    github_name: Mapped[str | None] = mapped_column(String(200))
    github_token: Mapped[str | None] = mapped_column(Text)  # encrypted
    github_refresh: Mapped[str | None] = mapped_column(Text)  # encrypted
    github_expires_at: Mapped[int | None] = mapped_column(BigInteger)  # unix seconds, when to renew. None: never expires
    atlassian_token: Mapped[str | None] = mapped_column(Text)  # encrypted
    atlassian_refresh: Mapped[str | None] = mapped_column(Text)  # encrypted
    atlassian_expires_at: Mapped[int | None] = mapped_column(BigInteger)  # unix seconds
    jira_cloud_id: Mapped[str | None] = mapped_column(String(100))
    jira_site: Mapped[str | None] = mapped_column(String(200))
    totp_secret: Mapped[str | None] = mapped_column(Text)  # encrypted, set while two-step verification is on
    totp_pending: Mapped[str | None] = mapped_column(Text)  # encrypted, the secret being set up and not confirmed yet
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)  # the last code accepted, so none is used twice
    session_version: Mapped[int] = mapped_column(default=0, server_default="0")  # bumped to sign out every session


class RecoveryCode(Base):
    """Single use codes for when the authenticator app is lost. Only a hash is stored."""
    __tablename__ = "recovery_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(200))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GuideSeen(Base):
    """A page whose guide this account has already seen, so it is not shown there again on its own (T-077)."""
    __tablename__ = "guides_seen"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    page: Mapped[str] = mapped_column(String(20), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class JiraBoard(Base):
    """T-068: how a project's team works in Jira, and what Verixa may do there by itself."""
    __tablename__ = "jira_boards"
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    methodology: Mapped[str] = mapped_column(String(10))            # kanban or scrum
    statuses: Mapped[str] = mapped_column(Text)                     # JSON list of {id, name, category}, in board order
    initial_status: Mapped[str] = mapped_column(String(40))         # status id where new bugs start
    done_status: Mapped[str] = mapped_column(String(40))            # status id of finished work
    auto_file: Mapped[bool]                                         # file bugs without asking for each one
    auto_done: Mapped[bool]                                         # move a task to Done when its tests pass
    sprint_field: Mapped[str | None] = mapped_column(String(60))    # this Jira site's id of the Sprint field
    set_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # who allowed the automation
    tried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))


class JiraTask(Base):
    """T-068: one Jira work item as last read, with the words that link it to tests and what the last run said of it."""
    __tablename__ = "jira_tasks"
    __table_args__ = (UniqueConstraint("project_id", "key", name="uq_jira_task"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(60))                   # Jira's issue type
    is_epic: Mapped[bool] = mapped_column(default=False)            # holds other tasks, so never finished by tests
    module: Mapped[str | None] = mapped_column(String(200))         # its Jira component, or its parent's title
    status_id: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(20))               # new, indeterminate or done
    assignee: Mapped[str | None] = mapped_column(String(200))
    sprint: Mapped[str | None] = mapped_column(String(200))         # its active sprint
    link: Mapped[str | None] = mapped_column(String(200))           # words a person chose instead of the title's
    verdict: Mapped[str | None] = mapped_column(String(12))         # passed, failed, partial or none, from the last run
    note: Mapped[str | None] = mapped_column(String(500))
    checked_sha: Mapped[str | None] = mapped_column(String(64))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    moved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when Verixa moved it to Done


class JiraMcpLink(Base):
    """T-065: a person's sign in to Atlassian's MCP server, which files approved bugs in Jira."""
    __tablename__ = "jira_mcp_links"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[str] = mapped_column(Text)  # encrypted JSON: client id, token address and tokens


class PasswordReset(Base):
    """A forgot password link. Only a hash of its token is stored, so a copy of the database cannot reset anyone."""
    __tablename__ = "password_resets"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PendingSignup(Base):
    """A sign up waiting for its email to be confirmed. The account is only created in users once the link is opened.
    The password is already hashed, and only a hash of the link's token is stored."""
    __tablename__ = "pending_signups"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Project(Base):
    """One connected repository and Jira project per user."""
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    repo: Mapped[str] = mapped_column(String(200))
    jira_key: Mapped[str] = mapped_column(String(50))
    jira_name: Mapped[str] = mapped_column(String(200))
    hook_id: Mapped[int | None] = mapped_column(BigInteger)
    connected_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL", name="fk_projects_connected_by"))
    webhook_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pr_comments: Mapped[bool] = mapped_column(default=False, server_default=text("false"))  # T-067: risk comment under each PR
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Membership(Base):
    """A person in somebody else's workspace (access.py). A workspace is known by its owner's user id; the owner has no row."""
    __tablename__ = "memberships"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # viewer, member or admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (UniqueConstraint("workspace_id", "email", name="uq_invitations_workspace_email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(254), index=True)  # stored lowercase
    role: Mapped[str] = mapped_column(String(10))
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditEntry(Base):
    """Who did what, from where. Plain numbers instead of foreign keys: the log outlives the accounts in it."""
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_workspace", "workspace_id", "id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    workspace_id: Mapped[int | None]
    user_id: Mapped[int | None]
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str] = mapped_column(String(300), default="")
    ip: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))


class SpecFile(Base):
    __tablename__ = "spec_files"
    __table_args__ = (UniqueConstraint("project_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    size: Mapped[int]
    test_count: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1, server_default="1")  # bumped on every update
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Collection(Base):
    """The project's single Postman collection."""
    __tablename__ = "collections"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    size: Mapped[int]
    request_count: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1, server_default="1")  # bumped on every update
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def ensure_columns() -> None:
    """create_all never alters a table that already exists, so add columns introduced after the first release."""
    existing = set(inspect(engine).get_table_names())
    if "users" in existing:
        columns = {c["name"]: c for c in inspect(engine).get_columns("users")}
        with engine.begin() as conn:
            for name, ddl in (("email", "VARCHAR(254) UNIQUE"), ("name", "VARCHAR(80)"),
                              ("password_hash", "VARCHAR(200)"), ("created_at", "TIMESTAMP WITH TIME ZONE"),
                              ("github_refresh", "TEXT"), ("github_expires_at", "BIGINT"),
                              ("totp_secret", "TEXT"), ("totp_pending", "TEXT"), ("totp_last_step", "BIGINT"),
                              ("session_version", "INTEGER NOT NULL DEFAULT 0")):
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))
            # Accounts made with an email have no GitHub identity until they link one.
            for name in ("github_id", "github_login"):
                if not columns[name]["nullable"]:
                    conn.execute(text(f"ALTER TABLE users ALTER COLUMN {name} DROP NOT NULL"))
    if "projects" in existing and "connected_by" not in {c["name"] for c in inspect(engine).get_columns("projects")}:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE projects ADD COLUMN connected_by INTEGER REFERENCES users (id) ON DELETE SET NULL"))
    for table in ("spec_files", "collections"):
        if table not in existing:
            continue
        if "revision" not in {c["name"] for c in inspect(engine).get_columns(table)}:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN revision INTEGER NOT NULL DEFAULT 1"))


def init_db() -> None:
    if engine.dialect.name == "postgresql":
        try:  # pgvector powers QA Memory next semester
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        except Exception as exc:
            logging.warning("Could not enable pgvector: %s", exc)
    Base.metadata.create_all(engine)
    ensure_columns()


request_slots = capacity.Slots(max(1, settings.db_connections - max(3, settings.db_connections // 6)))


async def get_db():
    """A request's database session. T-056: the request first waits, without holding a thread, for one of the slots.
    Before, requests past the pool's size blocked every worker thread while those holding a connection waited for a
    thread to finish on: with many people at once the whole server stood still and then answered 500."""
    if not await request_slots.take(timeout=20):
        raise HTTPException(503, "Verixa is very busy. Try again in a moment", headers={"Retry-After": "5"})
    db = SessionLocal()
    db.info["slot"] = True
    try:
        yield db
    finally:
        try:
            await run_in_threadpool(db.close)
        finally:
            step_aside(db)


def step_aside(db: Session) -> None:
    """Gives the request's slot back, once. Call it after db.commit() and before a wait of seconds (GitHub, a model),
    so slow requests never keep the quick ones out. The session still works afterwards."""
    if db.info.pop("slot", False):
        request_slots.give_back()
