# Setup

## Requirements
Python 3.11+, Node 20+, Docker (for PostgreSQL + pgvector), Git, Claude Code.

## Steps (fill commands in as the repo gets built, task T-010 to T-019)
1. Clone repo, copy `.env.example` to `.env`, fill keys.
2. Copy `CLAUDE.local.md.example` to `CLAUDE.local.md`, fill who you are.
3. Database: the team uses Neon (DATABASE_URL in the shared .env). For a local-only setup without Postgres,
   `DATABASE_URL=sqlite:///./data/verixa-local.db` works for the app and the tests (the tests always use their own
   SQLite file). With Docker: `docker compose up -d db`, then `alembic upgrade head`.
4. Backend: `python -m venv .venv`, `.venv\Scripts\pip install -r requirements-dev.txt`,
   `.venv\Scripts\python -m uvicorn backend.main:app --reload --port 8000`
5. Frontend: `cd frontend && npm ci && npm run build` (the backend serves the build), or `npm run dev` on :5173
6. Playwright and Newman for the runners and browser tests: `cd tests/e2e && npm ci && npx playwright install chromium`
   (Newman is pinned in tests/e2e, no global install)
7. Staging apps: Demo Shop `--app-dir staging/shop --port 8030`, Fernway `--app-dir staging/startup --port 8040`
   (see staging/README.md). `start.bat` starts everything on Windows.
8. Checks, as CI runs them: `ruff check .`, `mypy`, `python -m unittest discover -s tests -t .`, and in frontend
   `npm run typecheck && npm run build`. Browser tests: `cd tests/e2e && npx playwright test --project=<name>`.
   A task's proof: `python scripts/verify/run.py T-xxx`.
9. Claude Code: open the project, approve the Playwright MCP server when asked (.mcp.json). Confirm hooks load with `/hooks`.
10. Check the gate works: `python3 .claude/hooks/dependency_gate.py --selftest`
11. Windows: if `python3` is not found, replace it with `python` in .claude/settings.json (needs both of you to agree) and in the commands.

## Accounts needed
GitHub (OAuth App + test repo), Atlassian Cloud (Jira project + API token), Groq, OpenRouter, Gemini (free tiers).

## Demo environment
Staging app and test repo (T-018, D-017): the Demo Shop in `staging/`, run locally on port 8030. See staging/README.md.
It can move to its own GitHub repo and a hosted service later.
