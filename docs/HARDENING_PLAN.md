# Production hardening: plan and tracker

Read this first at the start of every session. 32 items in 7 phases, one phase at a time; stop after each phase and wait for "next".
Rules in short: work on `production-hardening`, one commit per item, never push to main or deploy without a yes, DONE only with proof,
no made-up numbers, ask before framework changes, paid services, destructive migrations or rewriting git history.

**Now (2026-12-26):** item 4 (roles, workspaces, invitations, audit log) is built, merged with `main` and tested on SQLite: the
whole unit suite and `tests/e2e/connect_team.spec.ts` in a browser. The Jira Board (T-068, #22) is merged in too: it uses the
workspace's Jira link, admins change its settings, members set a task's words, and its automation stops when the person who
approved it leaves, loses the admin role, or the project moves to another Jira project. Not yet run: migration `0014` on
PostgreSQL (CI does it once there is a pull request) and a real invitation email. Automatic bug filing is off until an admin
switches it on (user, 2026-12-26).

## Merging item 4 with main
**Steps 1 to 4 done 2026-12-26** (merge commit fa0d2e0). After #22 the migration is `0014`.

1. **Migration number.** `main` has its own `0011` (Jira MCP, T-065) and PR #21 adds `0012`. Rename `0011_workspaces_audit_log.py` to
   the next free number and set `revision` and `down_revision` to match (`0013` after `0012` once #21 is merged).
2. **New routes need a permission**, or `check_routes()` stops the server: `/api/jira/mcp/connect`, `/callback`, `/disconnect`
   (`backend/jira_mcp.py`) and `/api/github/pr-comments` (`backend/pr_comment.py`, PR #21). Proposed: `allow("connect")`.
   Both files import `current_user` from `.api`; it is now in `.access`.
3. **Whose links.** `post_risk` in PR #21 uses the workspace owner's GitHub token; it should use `access.connector()`, like the rest.
   Check the same for the Jira MCP link when a member approves a ticket.
4. **Connect page.** Disable the Jira MCP button and the pull request comment switch when `canConnect` is false.
5. Then run `tests/test_roles.py`, the whole test suite, and the browser tests (`tests/e2e/profile.spec.ts` covers the Profile page).

**Scope (user, 2026-12-25):** this is for the Verixa startup product, not the FYP. So the base is this repository, not `verixa-uni`
(the university repository with `verixa-fyp2`), and nothing is copied from there unless the user asks.

## Stack
| Part | What it is |
|---|---|
| Frontend | React 18.3.1, TypeScript 5.6, Vite 6.4.5, hand-written CSS, no UI library. Pages: landing, auth, dashboard, privacy, terms |
| Backend | Python, FastAPI, SQLAlchemy 2, Alembic. It also serves the built frontend. One process |
| Database | PostgreSQL + pgvector (Neon); SQLite in tests |
| Auth | Email + password with email verification, GitHub OAuth, TOTP two-step. Session in a signed cookie, ended through `session_version` in the database |
| AI | Google ADK agents, LiteLLM. Chains: Groq, OpenRouter, Gemini (`backend/llm/config.yaml`) |
| Integrations | GitHub (OAuth, webhook), Jira (Atlassian OAuth, or one API token), Playwright and Newman runners |
| Hosting | **None yet.** Runs on a laptop behind ngrok. No Dockerfile; docker-compose has only a database |
| CI | GitHub Actions on every PR: ruff, mypy, unit tests, frontend build |

A real backend and database exist, so nothing has to be proposed there. A company is a workspace: its owner's account and the
people they invited (item 4, `backend/access.py`), with one project. Per-company limits and cache keys (items 10, 22) build on that.

## Base branch
`verixa-fyp2` is not in this repository. It is in `verixaoffical-spec/verixa-uni`, last commit 2026-11-23, 232 files. `main` here is
from 2026-12-24, 755 files. fyp2 has screens main has not: QA Memory and Trends (FYP-2 tasks, locked by the backlog here).
**Base: `main` of this repository**, after open PRs #10, #12, #13, #14 and #15 are merged (#10 is the test sandbox and
#13 is PostgreSQL in CI; phases 1 and 2 need both). This branch starts from `main` 96690aa for now.

## Baseline, 2026-12-25
Measured on the team laptop (2 cores) with the seeded local test server. Compare later numbers only with the same setup.

| Lighthouse 12 (one run each) | Perf | A11y | Best practices | SEO | LCP | CLS | TBT |
|---|---|---|---|---|---|---|---|
| Landing, mobile | 90 | 100 | 100 | 100 | 3.1 s | 0 | 40 ms |
| Landing, desktop | 99 | 100 | 100 | 100 | 0.8 s | 0.001 | 0 ms |
| Login, mobile | 87 | 100 | 100 | 66* | 2.9 s | 0 | 200 ms |
| Login, desktop | 97 | 100 | 100 | 66* | 0.8 s | 0.002 | 100 ms |
| Dashboard (Risk), mobile | 76 | 93 | 96 | 58* | 3.1 s | **0.119** | 390 ms |
| Dashboard (Risk), desktop | 77 | 93 | 96 | 58* | 0.9 s | **0.491** | 0 ms |

\* Low on purpose: these pages are kept out of search engines. Login and dashboard were measured through a local proxy that removes
`Cross-Origin-Opener-Policy`, which Lighthouse cannot trace.

| JS and CSS before first paint | JS raw / gzip | CSS raw / gzip |
|---|---|---|
| Landing | 166.7 / 54.7 KB | 40.3 / 10.5 KB |
| Auth | 179.3 / 57.4 KB | 28.5 / 7.6 KB |
| Dashboard | 232.2 / 76.2 KB | 133.7 / 27.9 KB |

| API (`scripts/perf/api_bench.py`, SQLite, one user) | Median | P95 | SQL | Bytes |
|---|---|---|---|---|
| /api/runs?limit=50 | 53 ms | 59 ms | 6 | 417,305 |
| /api/analysis/repo-pulls | 32 ms | 42 ms | 6 | 101,136 |
| /api/workflow | 22 ms | 25 ms | 10 | 3,519 |
| /api/tickets | 21 ms | 27 ms | 3 | 35,349 |
| /api/analysis/pull-requests | 18 ms | 22 ms | 4 | 114,876 |
| /api/analysis/overview | 16 ms | 20 ms | 4 | 31,778 |
| /api/session | 8 ms | 9 ms | 5 | 261 |

Under load (saved T-056 run on local PostgreSQL, not repeated today): 25 people P95 1.0 s, 100 people 5.9 s, 300 people 8.9 s, no wrong answers.

## The 32 items
Status: DONE (with proof), PARTLY, MISSING, N/A, NEEDS SETUP.

| # | Item | Status | What is there, what is missing |
|---|---|---|---|
| 1 | Integration tests | DONE | 877 unit and integration tests. CI also runs them on PostgreSQL, runs the critical flows from sign up to Jira filing, and proves with `scripts/verify/break_flows.py` that breaking a flow fails. No billing |
| 2 | Argon2id | DONE | Argon2id with 19 MiB, 2 passes, 1 lane for passwords and recovery codes (`backend/accounts.py`); an old scrypt hash is upgraded at login. In `main` since #16 |
| 3 | Hide API keys | PARTLY | Built bundle: no key. History of all branches here: no live key (two fake private keys in redaction tests). OAuth tokens are encrypted, with a key derived from SECRET_KEY. Not scanned: `verixa-uni`. **Keys were pasted in chat on 2026-12-25 and need rotating** |
| 4 | RBAC | PARTLY | Owner, admin, member and viewer checked on every `/api` route; invitations and the Team section on Profile. Proof: `tests/test_roles.py`, `tests/e2e/connect_team.spec.ts`. Missing: the migration tried on PostgreSQL |
| 5 | SQL injection | PARTLY | ORM everywhere; the only built SQL is fixed column names in startup migrations (`backend/db.py`). Missing: a minimum-permission database user (`.env` uses Neon's owner) |
| 6 | Rate limiting | PARTLY | Login, sign-up, reset, two-step, library saves, invitations; and per workspace and hour AI jobs (`AI_PER_HOUR`) and test runs (`TEST_RUNS_PER_HOUR`), all with `Retry-After`. Proof: `tests/test_limits.py`. In memory, so per server and lost on restart. Missing: Redis, once there is more than one server |
| 7 | Secure cookies | DONE | HttpOnly, SameSite=Lax, Secure on HTTPS, new session at login, logout ends every session, Origin check on state changes, no tokens in browser storage. A session ends 14 days after signing in, also when it is used daily (`tests/test_session_end.py`) |
| 7a | SSRF, test isolation | PARTLY | The staging address is set by the server's owner and must look like staging. With `TEST_SANDBOX=docker` (T-058, in `main`) uploaded tests reach only staging and `SANDBOX_ALLOWED_HOSTS`, never the metadata address or the server's own ports; the server warns at start when it is public and the sandbox is off. Missing: switched on where Verixa is hosted |
| 7b | Prompt injection | PARTLY | PR text is marked as data, secrets are removed, rules decide the label, models have no tools, a person approves each ticket. Eval injection case passes on both Groq models |
| 7c | Webhooks | PARTLY | GitHub signature checked on every delivery. There is no Jira webhook |
| 7d | Headers, scan, audit log | PARTLY | CSP and security headers present. CI job `dependency-scan` fails on a known vulnerability (pip-audit; npm audit at high for frontend; tests/e2e report only, Newman has no fixed release); Vite 6.4.6 fixes the critical dev-server advisory. Audit log: see item 4 |
| 8 | N+1 queries | DONE | T-057 took /api/runs from 353 to 6 statements. Saving GitHub's pull request list and the received invitations no longer ask once per row. `tests/test_flat_queries.py` opens 13 lists with 2 and with 12 rows and expects the same number of statements |
| 9 | Pagination | PARTLY | Pull Requests, Tickets and Test Runs answer their newest rows with a `total`, and "Show more" asks for the rest (up to 1000, 1000 and 200). The activity log has "Show older". Proof: `tests/test_paging.py`, `tests/e2e/pull_requests.spec.ts`. Missing: the analysis feed (200) and the drafts of one pull request (50) have a limit but do not say when there is more |
| 10 | Redis caching | PARTLY | Overview and PR feed are cached in memory per project. An analysed commit is not scored again. No Redis |
| 11 | API timeouts | PARTLY | Outside calls stop after 15 to 20 s; PR #15 adds a limit per GitHub read. An analysis or drafting that needs more than 25 s answers 202 and goes on; the page asks again until it has the result (`backend/long_jobs.py`). Proof: `tests/test_long_jobs.py`. Missing: the page's waiting tried in a browser |
| 12 | Debounced search | DONE | The Pull Requests search filters the loaded rows at once and, when there are more, asks the server 300 ms after the last key; answers for earlier words are dropped. The other searches filter lists already in the browser |
| 13 | WebP | DONE | Logo and video poster are WebP. Remaining PNG/JPG: favicon, touch icon, social card, poster fallback |
| 14 | Lazy images | DONE | Evidence screenshots load lazily; the rest are small logos in view |
| 15 | Brotli | DONE | Brotli (quality 5) when the browser accepts `br`, gzip otherwise; same exclusions and no range compression (`backend/compress.py`). Proof: `tests/test_web_delivery.py` |
| 16 | Layout shift | MISSING on dashboard | Public pages 0 to 0.002. Dashboard 0.119 mobile, 0.491 desktop |
| 17 | Responsive | PARTLY | Phone and desktop covered by browser tests. The six widths and 44 px targets are not checked |
| 18 | Skeletons | PARTLY | On Risk and Pull Requests. Other views not checked one by one |
| 19 | Empty states | PARTLY | Present in several views. Wording not checked one by one |
| 20 | Optimistic UI | MISSING | None found. Few small reversible actions exist, so scope is small |
| 21 | Page transitions | PARTLY | Transitions exist and reduced motion is respected. Durations not measured |
| 21a | WCAG 2.1 AA | PARTLY | Public pages 100. Dashboard 93: contrast of avatar initials, one ARIA attribute, labels that differ from their text |
| 22 | Background queue | MISSING | Work runs inside the web process with limits. A restart loses it (PR #15 marks lost analyses failed) |
| 23 | Idempotency | PARTLY | Unique rows per commit and per ticket. Approving and filing a ticket lock its row (`tickets_api._locked`), so two servers never file it twice; proof in `tests/test_gate_three.py`. Missing: Run Now is still stopped in memory only, because a run cut off by a restart stays `running` in the database; needs item 25 (shared run state). No payments |
| 24 | Circuit breakers | PARTLY | Models: after 3 provider failures in a row a model is skipped for 60 s, then one try decides again; a bad answer does not count; all tripped means all are tried (`agents/llm.py`, used by `ask` and the analysis writers). Proof: `tests/test_circuit_breaker.py`. Per process until item 25. GitHub and Jira: timeouts and a kept approval, no breaker |
| 25 | Stateless servers | MISSING | Run state, limits, locks and caches in memory; evidence on local disk |
| 26 | Horizontal scaling | MISSING | `/health` and connection pooling exist. No container, no separate worker |
| 27 | Load balancing | MISSING | Needs 22, 25 and 26 first |
| 28 | Backups | MISSING | Nothing in the repository. Neon's own restore window is not checked |
| 29 | Structured logs | DONE | `LOG_FORMAT=json`: every line (app, uvicorn, access with method/path/status, agent trace events) is one JSON object on stdout (`backend/logs.py`); plain text otherwise. Proof: `tests/test_json_logs.py` and a real uvicorn start |
| 30 | OpenTelemetry | MISSING | |
| 31 | P95 latency | PARTLY | Every answer has `Server-Timing: app;dur=` (time to first byte); with `LOG_FORMAT=json` one `verixa.http` line per request (route template, status, ms), and `scripts/p95.py` prints p50/p95 per route (`backend/latency.py`). Local SQLite baseline, 100 requests each: `/` p95 4.4 ms, `/api/session` 2.7 ms, `/health` 4.5 ms. Model calls in `model_calls`. Missing: a target and an alert, once hosted |
| 32 | Auto rollback | MISSING | Needs hosting |

## Found during the audit
1. **Shared Neon database: migration stamp is behind.** It says 0007, the code is at 0010, and the tables already match the code. `alembic upgrade head` would fail with "table already exists". **Fixed 2026-12-25:** stamped, `alembic current` says `0010 (head)`. No table or row changed. An empty table no code uses, `ticket_drafts`, is still there.
2. **npm vulnerabilities.** **Fixed 2026-12-26:** Vite 6.4.6 and semver via `npm audit fix`; Newman 6.2.3 still pulls 1 critical and 12 high (no fixed release), so CI reports tests/e2e without failing; run collections with TEST_SANDBOX=docker. Vite: 1 critical, fixed by 6.4.6. Newman's dependencies: 20 (1 critical, 12 high); npm offers only an old Newman as a fix. Newman runs customers' collections, so this matters. Python: none known.
3. **Landing page reviews** name three people nobody has confirmed. Rule 6 forbids them. **Removed 2026-12-25** on this branch, with their navbar link and styles.
4. **Astryx needs React 19+**; Verixa is on 18.3.1. **Decided:** stay on 18, no Astryx; Verixa's own components take its place.

## Phase 0B: tools
| Tool | Status |
|---|---|
| Hairline | Installed in `.claude/skills` (hairline-create, hairline-adopt) |
| Hallmark | Installed in `.claude/skills`. The installer's scanner says medium risk; its scripts were read: it calls an image service only with `TOGETHER_API_KEY`, and its edit hook is not installed |
| Unslop | Plugin installed and enabled, user scope |
| Astryx | Skipped, needs React 19 |
| 21st.dev | NEEDS SETUP: the user runs `npx -y @21st-dev/cli@latest setup` and signs in |

Phase 0C: the rules are in `CLAUDE.md`.

## Questions
1. Base branch: answered, this repository's `main` (startup product, not the FYP).
2. React: answered, stay on 18.
3. **Open.** Hosting: which provider? Items 26 to 28 and 32 depend on it.
4. Reviews: answered, removed.
5. Neon stamp: answered, done.
