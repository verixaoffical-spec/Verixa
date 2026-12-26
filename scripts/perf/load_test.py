"""T-056: many people at once. Starts the real server, signs in many accounts and reads and writes as they would.

    python scripts/perf/load_test.py                                     its own SQLite file
    python scripts/perf/load_test.py --database-url postgresql://...     an empty LOCAL PostgreSQL database
    python scripts/perf/load_test.py --users 50,200 --seconds 10

Fails (exit 1) when any answer is wrong or lost, when one account sees another's data, or when a saved value is not in
the database afterwards. It replaces every table, so it refuses a PostgreSQL that is not on this machine.
"""
import argparse
import asyncio
import base64
import json
import os
import random
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
SECRET = "load-test-secret-key-0123456789"
ACCOUNTS = 200
PRS_EACH = 40
SPEC = "import {{ test, expect }} from '@playwright/test';\ntest('t{n}', async ({{ page }}) => {{ await page.goto('/'); await expect(page).toHaveURL('/'); }});\n"
READS = ("/api/session", "/api/analysis/pull-requests", "/api/analysis/overview?days=30", "/api/analysis/repo-pulls",
         "/api/runs?limit=20", "/api/tickets")
PUBLIC = ("/", "/health", "/login", "/sitemap.xml")


def arguments() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--database-url", default="")
    p.add_argument("--users", default="25,100,300", help="people at the same time, one round each")
    p.add_argument("--seconds", type=float, default=10, help="length of each round")
    p.add_argument("--out", default="")
    return p.parse_args()


def prepare(url: str) -> str:
    if not url:
        file = Path(tempfile.gettempdir()) / "verixa-load.db"
        file.unlink(missing_ok=True)
        return "sqlite:///" + str(file).replace("\\", "/")
    if not url.startswith("sqlite") and urlsplit(url).hostname not in ("localhost", "127.0.0.1"):
        sys.exit("Refusing to run: this replaces every table, so the database must be on this machine.")
    return url


def seed() -> list[int]:
    from datetime import datetime, timedelta, timezone

    from backend.agent_db import AgentBase, PullRequest, RiskAssessment, dump, init_agent_db
    from backend.db import Base, Project, SessionLocal, User, engine, init_db
    AgentBase.metadata.drop_all(engine)
    Base.metadata.drop_all(engine)
    init_db()
    init_agent_db()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        users = [User(email=f"load{i}@example.com", name=f"Load {i}") for i in range(ACCOUNTS)]
        db.add_all(users)
        db.flush()
        projects = [Project(user_id=u.id, repo=f"load/repo{i}", jira_key="QA", jira_name="QA", webhook_verified_at=now)
                    for i, u in enumerate(users)]
        db.add_all(projects)
        db.flush()
        for p in projects:
            for n in range(1, PRS_EACH + 1):
                at = now - timedelta(hours=n * 11)
                db.add(PullRequest(project_id=p.id, repo=p.repo, number=n, title=f"PR {n}", author=f"dev{n % 5}", state="open",
                                   html_url=f"https://github.com/{p.repo}/pull/{n}", head_sha=f"{n:040x}", head_ref=f"f/{n}",
                                   base_ref="main", gh_created_at=at, gh_updated_at=at, listed_at=now))
                label = ("High", "Medium", "Low")[n % 3]
                db.add(RiskAssessment(project_id=p.id, repo=p.repo, pr_number=n, head_sha=f"{n:040x}", title=f"PR {n}",
                                      author=f"dev{n % 5}", state="scored", risk_label=label, base_label=label, score=n % 10,
                                      module=f"src/m{n % 6}", modules_touched=dump([f"src/m{n % 6}"]), reasoning="x" * 600,
                                      risk_factors=dump(["size", "auth"]), created_at=at, updated_at=at + timedelta(seconds=30)))
        db.commit()
        ids = [u.id for u in users]
    engine.dispose()
    return ids


def cookie(uid: int) -> str:
    from itsdangerous import TimestampSigner
    return TimestampSigner(SECRET).sign(base64.b64encode(json.dumps({"uid": uid, "ver": 0, "auth_at": int(time.time())}).encode())).decode()


async def round_of(base: str, ids: list[int], people: int, seconds: float, written: dict) -> dict:
    import httpx
    times: list[float] = []
    problems: dict[str, int] = {}
    stop = time.perf_counter() + seconds

    def wrong(what: str) -> None:
        problems[what] = problems.get(what, 0) + 1

    async def person(k: int, client: httpx.AsyncClient) -> None:
        index = k % len(ids)
        jar = {"Cookie": f"session={cookie(ids[index])}"}
        rng = random.Random(k)
        while time.perf_counter() < stop:
            start = time.perf_counter()
            pick = rng.random()
            path = "write"
            try:
                if pick < 0.08 and k < len(ids):  # one writer per account, so the last value written is known
                    name = "Load " + "".join(rng.choices("abcdefghij", k=8))
                    r = await client.post("/api/account/name", json={"name": name}, headers=jar)
                    if r.status_code == 200:
                        written[ids[index]] = name
                elif pick < 0.2:
                    path = rng.choice(PUBLIC)
                    r = await client.get(path)
                else:
                    path = rng.choice(READS)
                    r = await client.get(path, headers=jar)
                    if r.status_code == 200 and path in READS[:2] and (r.json().get("project") or {}).get("repo") != f"load/repo{index}":
                        wrong("ANOTHER ACCOUNT'S DATA")
                if r.status_code != 200:
                    wrong(f"{path.split('?')[0]} answered {r.status_code}")
            except httpx.HTTPError as exc:
                wrong(f"{path.split('?')[0]} {type(exc).__name__}")
            times.append((time.perf_counter() - start) * 1000)
            await asyncio.sleep(rng.uniform(0.05, 0.25))  # a very fast reader

    limits = httpx.Limits(max_connections=people, max_keepalive_connections=people)
    began = time.perf_counter()
    async with httpx.AsyncClient(base_url=base, timeout=40, limits=limits) as client:
        await asyncio.gather(*(person(k, client) for k in range(people)))
    took = time.perf_counter() - began
    times.sort()
    at = lambda q: round(times[min(len(times) - 1, int(len(times) * q))])
    return {"people": people, "requests": len(times), "per_second": round(len(times) / took, 1),
            "median_ms": round(statistics.median(times)), "p95_ms": at(0.95), "p99_ms": at(0.99), "max_ms": round(times[-1]),
            "problems": problems}


async def storm(base: str, ids: list[int]) -> dict:
    """Twenty saves of the same new file at the same moment: exactly one may win, the rest must be told of the conflict."""
    import httpx
    async with httpx.AsyncClient(base_url=base, timeout=40) as client:
        answers = await asyncio.gather(*(client.post(
            "/api/library/apply", json={"specs": [{"name": "race.spec.ts", "text": SPEC.format(n=n)}]},
            headers={"Cookie": f"session={cookie(ids[0])}"}) for n in range(20)))
    codes = sorted(r.status_code for r in answers)
    return {str(c): codes.count(c) for c in set(codes)}


def stored(written: dict) -> list[str]:
    from sqlalchemy import func, select

    from backend.db import Project, SessionLocal, SpecFile, User
    lost = []
    with SessionLocal() as db:
        for uid, name in written.items():
            user = db.get(User, uid)
            if not user or user.name != name:
                lost.append(f"account {uid}: {user and user.name!r} instead of {name!r}")
        specs = db.scalar(select(func.count(SpecFile.id)).join(Project, Project.id == SpecFile.project_id))
        if specs != 1:
            lost.append(f"{specs} copies of race.spec.ts instead of 1")
    return lost


def main() -> int:
    args = arguments()
    url = prepare(args.database_url)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    os.environ.update({"DATABASE_URL": url, "PUBLIC_URL": base, "SECRET_KEY": SECRET, "AGENT_TRACE_CONSOLE": "0",
                       "AGENT_TRACE_FILE": str(Path(tempfile.gettempdir()) / "verixa-load-trace.jsonl"),
                       **{n: "load-test-value-0123456789" for n in ("WEBHOOK_SECRET", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET",
                                                                    "ATLASSIAN_CLIENT_ID", "ATLASSIAN_CLIENT_SECRET")},
                       **{n: "" for n in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "SMTP_HOST")}})
    ids = seed()
    log = Path(tempfile.gettempdir()) / "verixa-load-server.log"
    written: dict[int, str] = {}
    rounds = []
    import httpx
    with log.open("w", encoding="utf-8") as out:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(port), "--no-access-log"],
                                  cwd=ROOT, stdout=out, stderr=out)
        try:
            for _ in range(120):
                try:
                    if httpx.get(base + "/health", timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            else:
                sys.exit(f"The server did not start. See {log}")
            time.sleep(15)  # the agents load in the background right after a start; measure the server as it runs all day
            for people in (int(n) for n in args.users.split(",")):
                r = asyncio.run(round_of(base, ids, people, args.seconds, written))
                rounds.append(r)
                print(json.dumps(r), flush=True)
            race = asyncio.run(storm(base, ids))
            print("20 saves of one file at once:", race, flush=True)
        finally:
            server.terminate()
            server.wait(15)
    lost = stored(written)
    bad = [p for r in rounds for p in r["problems"].items()]
    if race.get("200") != 1 or set(race) - {"200", "409"}:
        bad.append(("race", 1))
    print(f"names checked in the database: {len(written)}, lost: {len(lost)}", *lost[:5], sep="\n  ")
    if args.out:
        Path(args.out).write_text(json.dumps({"database": url.split(":")[0], "rounds": rounds, "race": race,
                                              "names_checked": len(written), "lost": len(lost)}, indent=2) + "\n", encoding="utf-8")
    print("FAIL" if bad or lost else "PASS")
    return 1 if bad or lost else 0


if __name__ == "__main__":
    sys.exit(main())
