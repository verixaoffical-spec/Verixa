# Verixa

An agentic AI QA engineer. Verixa watches a GitHub pull request, scores its risk, runs the right Playwright and
Newman tests on staging, drafts tests for code nothing covers, collects evidence, and drafts a Jira ticket for each
real bug. A human approves every step that matters.

A startup product by Farheen Imam and Arisha Mumtaz.

**Using Verixa:** [user guide](docs/USER_GUIDE.md). **Installing it:** [installation and operations](docs/DEPLOYMENT.md).

## Status at a glance (2026-12-26)

**78 of 84 version 1.0 tasks are done and verified.** Each one has a PASS row in `docs/VERIFICATION.md`, written by
`scripts/verify/run.py`. What is left waits for one real Jira filing (see "What is left").

### What is done
| Area | What works | Tasks |
|---|---|---|
| Platform | FastAPI backend, Neon PostgreSQL + pgvector, Alembic migrations, ADK agent sessions stored in Postgres, CI (ruff, mypy, unit tests, frontend build) | T-010..T-019 |
| Sign-in and connections | Sign up, email verification, login, 2FA, password reset, one login for GitHub + Jira, automatic webhook setup, signed webhook receiver | T-020..T-022 |
| Test Library | Upload Playwright specs and Postman collections with live preview, parsed and stored; LLM router with fallback and logging of every model call | T-023..T-026 |
| Analysis + Manager Agents | Fetch the PR diff, score risk (rules, defect history, new-module size, code-impact checks, majority vote of 3), list test areas. The Manager validates, retries at most 3 times, and sends disagreements to a human | T-030..T-036, T-038, T-039, T-083, T-088 |
| Pull Requests page | PR list, risk, reasoning, file graph, Re-Analyze (unchanged in this round) | T-036, T-085 |
| Gate 1: Run Now | Nothing runs until a person presses Run Now (ADK pause/resume) | T-046 |
| Test Agent | Picks relevant Playwright and Newman tests, runs them on staging (timeout retry once), and sorts each failure: real bug, timeout, or left for a person when the evidence does not decide. `deployment_pending` is never a failure | T-040..T-045 |
| Evidence | Screenshots, traces, console and network logs stored on disk, Results screen, Playwright Trace Viewer, evidence bundles for the Report Agent | T-060..T-064 |
| Secret redaction | Keys, tokens, passwords, webhook URLs, card numbers and tricks against them are removed before any model call or ticket | T-070, T-076 |
| Coverage gaps + drafted tests | Finds changed code no test covers and drafts a test for it. Every draft is compiled before anyone sees it | T-047, T-048, T-051 |
| Gate 2: drafted tests | A draft enters the Test Library only after a person approves it | T-049 |
| Report Agent | Root cause with log citations; one ticket draft per real bug with expected and actual values | T-071, T-072, T-075 |
| Gate 3: ticket + Jira filing | A ticket is filed to Jira only after approval. If Jira fails, the approval is kept and "Try filing again" works, with no double filing | T-074 |
| GitHub: comment on pull requests (optional) | Under **GitHub features** on the Connect page. After each analysis Verixa writes the risk, the reasoning and what to test under the pull request, and edits that one comment on the next push instead of adding another. Off by default; secrets are hidden first | T-067 |
| Jira Board | **Jira Board** in the menu: choose Kanban or Scrum, see every task of the Jira project in its real statuses with what the last test run said about it. Options: **file bugs in Jira automatically** (in the first status, and the active sprint in Scrum, with the failing screenshot; a repeat failure is a comment on the open bug), **move tasks to Done when their tests pass** (never with a failing related test), and **use Jira MCP**. Off, every bug waits for approval as before | T-068 (in review) |
| Jira MCP (optional) | **Connect Jira MCP** on the Connect page signs in to Atlassian's MCP server, which then files approved bugs (tool `createJiraIssue`). Without it, or when it refuses, Verixa files with Jira's API. A project without a Bug type gets a Task labelled bug | T-065 (in review) |
| Agent Workflow page | Shows each PR moving through the agents and the three gates, built only from recorded events | T-086 |
| Guide for new users | The Verixa logo as an AI agent walks a first visit through every page, step by step. Shown once per page and account, also after logging out; click the character in the corner to see it again | T-077 |
| Test Runs tables | Outcome bar, pass rate, outcome filter and expected-against-received for a failed test | T-078 |
| Dashboard | Overview analytics from saved data, premium risk screens, live agent views, branches, results, tickets | T-084, T-089 |
| Staging apps | Demo Shop (port 8030) and Fernway startup app (port 8040) with switchable known bugs, for real test runs | T-018, T-087 |
| Website | Landing, privacy and terms pages tuned for production: self-hosted fonts, gzip, long caching for hashed files, WebP images, strict security headers, SEO (meta, Open Graph, JSON-LD, sitemap, robots.txt), and GEO for AI assistants (FAQ readable without JavaScript, FAQ structured data, `llms.txt`) | web delivery |

Eval results: drafted tests 96% (25 cases), Report Agent 26/26. Models per task (T-090, `docs/MODELS.md`): GPT OSS 20B
for analysis and decisions, GPT OSS 120B for drafted tests and reports, Gemini Flash last.
Lighthouse on the landing page, one local run on 2026-12-12: performance 95 on mobile and 98 on desktop (earlier runs on
the same computer were lower, so expect some spread); accessibility, best practices and SEO all 100.

### What is left
Everything left waits for one real Jira filing: Jira keys in `.env` (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`), or a
linked Atlassian account. `docs/REVIEW_PACK.md` has the Jira steps.

| Task | What is needed | Who |
|---|---|---|
| T-073 | One real Jira filing with a real Jira account, run with `--manual` by a person (IN REVIEW) | Arisha |
| T-065 | Jira MCP: built and tested with Atlassian's answers faked; one real filing through MCP (IN REVIEW) | Farheen |
| T-068 | Jira Board: built and tested against a small fake Jira; one run against the real Jira site (IN REVIEW) | Farheen |
| T-080 | End-to-end test of the full loop, once T-073 is DONE | Both |
| T-081 | Product documentation: written ([user guide](docs/USER_GUIDE.md), [deployment](docs/DEPLOYMENT.md)); closes after T-080 | Both |
| T-082 | Product demo script and rehearsal (after T-080) | Both |

Version 2.0 features (T-100 QA Memory, T-110 Suggest a Fix, T-120 Regression Comparison, T-130 Risk Trends,
T-140 final) are planned and not started. Full list: `docs/BACKLOG.md`.

### Before going live
- Set `PUBLIC_URL` in `.env` to the real https address. The sitemap, canonical links, social previews and HSTS use it.
- Set a strong `SECRET_KEY` (the app refuses a weak one) and `TOTP_ENCRYPTION_KEY`.
- Fill `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` to file tickets (or link Jira on the Connect page; Jira MCP there is
  optional and signs in at Atlassian, returning to `PUBLIC_URL/api/jira/mcp/callback`), and at least one of `GROQ_API_KEY`,
  `OPENROUTER_API_KEY`, `GEMINI_API_KEY` for model-written explanations (the agents work rules-first without them).
- Build the frontend (`cd frontend && npm ci && npm run build`); the backend serves the build.

## Quick start
```bash
cp .env.example .env            # fill the values, never commit .env
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m alembic upgrade head                    # again after every update, for new tables
cd frontend && npm ci && npm run build && cd ..
cd tests/e2e && npm ci && npx playwright install chromium && cd ../..     # Run Now needs these
.venv/Scripts/python -m uvicorn backend.main:app --port 8000
```
Open http://localhost:8000. On Windows, `start.bat` starts the app and the staging apps. Full steps: `docs/DEPLOYMENT.md`.

## Checks
```bash
ruff check . && mypy
python -m unittest discover -s tests -t .
cd frontend && npm run typecheck && npm run build
cd tests/e2e && npm ci && npx playwright install chromium && npx playwright test --project=<name>
python scripts/verify/run.py T-xxx      # the proof for one task
```

## Hard rules the product keeps
- Three human gates: Run Now, drafted tests, ticket.
- The Manager retries at most 3 times.
- `deployment_pending` is never reported as a failure.
- Secrets are stripped before any model call or ticket.
- Every ticket claim cites a log line.
- Model names live only in `backend/llm/config.yaml`.

## Where things are
| Need | File |
|---|---|
| What is working right now | docs/STATUS.md |
| What is left to do | docs/BACKLOG.md |
| Who owns what | docs/CONTRIBUTIONS.md |
| Proof a task works | docs/VERIFICATION.md |
| Latest session notes | docs/sessions/ (newest file) |
| Security | docs/SECURITY.md |
| Testing and evals | docs/TESTING.md |
| Use Verixa | docs/USER_GUIDE.md |
| Install and run it | docs/DEPLOYMENT.md |
| Work on its code | docs/SETUP.md |
| How we use git and Claude Code | CONTRIBUTING.md |
| Why we chose X | docs/DECISIONS.md |
