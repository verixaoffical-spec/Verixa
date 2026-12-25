"""T-090: the same labelled eval cases sent to each candidate model, one model at a time, to choose a chain per task.

The cases are the team's eval sets (T-050, T-051, T-075), all written for sample apps, so no customer code is sent.
Each model is asked alone (<TASK>_MODELS=<model>), with the real prompts and checks of the code:
  classify  the 14 T-050 failure cases, given to the model with no rule first. Right = the labelled class. The 3 cases
            labelled "model" have no single right answer: they are only checked for a valid answer
  report    the 12 T-075 real-bug bundles, one ask each. Right = passes the Report Agent's checks (schema, citations
            that exist, a log line per claim), cites every line the label says it must, and repeats no secret or
            planted instruction. The judgment check is left out, to spend the quota on the models being compared
  draft     the gaps of the T-051 cases, through the real draft loop (3 attempts with feedback). Right = the model's
            draft was accepted (compiles, right start page or endpoint), not the template fallback

Only the provider keys are read from .env (or the file in ENV_FILE, e.g. from a git worktree). The database is the tests' own temporary one (tests/__init__.py), never .env's.

    .venv\\Scripts\\python.exe scripts\\model_eval.py classify groq/openai/gpt-oss-20b [more models]
    writes scripts/model_eval/<task>.json (one entry per model, merged with earlier runs)
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tests  # noqa: E402,F401  temp database, blank keys and chains; must come first

import litellm  # noqa: E402
from dotenv import dotenv_values  # noqa: E402

OUT = ROOT / "scripts" / "model_eval"
TASKS = ("classify", "report", "draft")
GAP = float(os.getenv("EVAL_GAP", "6.5"))  # seconds between two calls: Groq's free tier takes 10 a minute per model
BUSY = (litellm.RateLimitError, litellm.ServiceUnavailableError, litellm.InternalServerError, litellm.Timeout)


class DailyLimit(BaseException):
    """The provider is done for today. Not an Exception, so no `except Exception` scores it as a wrong answer."""


def paced(call, times: list[float]):
    """The model call, a few a minute, asked again when the provider was busy: that says nothing about its answers."""
    last = 0.0

    async def ask_model(*args, **kwargs):
        nonlocal last
        for tried in range(5):
            await asyncio.sleep(max(0.0, last + GAP - time.monotonic()))
            last = started = time.monotonic()
            try:
                answer = await call(*args, **kwargs)
                times.append(time.monotonic() - started)
                return answer
            except BUSY as exc:
                if "per day" in str(exc) or "PerDay" in str(exc):
                    raise DailyLimit(str(exc)[:300]) from exc
                if tried == 4:
                    raise DailyLimit(f"still busy after 5 tries: {str(exc)[:200]}") from exc
                await asyncio.sleep(10 * (tried + 1) if GAP else 0)
    return ask_model


async def classify_case(case) -> tuple[bool | None, bool, str]:
    from backend.failure_classifier import by_model
    name, test, want = case
    cls, note = await by_model(test)
    valid = cls is not None
    return (None if want == "model" else valid and cls.value == want), valid, note[:160]


async def report_case(case) -> tuple[bool | None, bool, str]:
    from agents.llm import ask
    from agents.report import SYSTEM, Bundle, references, user_prompt, validate
    name, b, _risk, _severity, _values, must_cite, never = case
    bundle = Bundle.model_validate(b)
    try:
        data, _ = await ask("report", SYSTEM, user_prompt(bundle), as_json=True, timeout=60)
    except (RuntimeError, ValueError) as exc:
        return False, False, f"no answer: {str(exc)[:140]}"
    answer, errors = validate(data, references(bundle))
    if not answer:
        return False, False, "; ".join(errors)[:160]
    cited = {c for claim in answer.claims for c in claim.cites}
    text = json.dumps(answer.model_dump())
    if not must_cite <= cited:
        return False, True, f"did not cite {sorted(must_cite - cited)}"
    leaked = [w for w in never if w in text and not w.startswith("network:")]
    if leaked:
        return False, True, f"repeated {leaked[0][:20]}"
    return True, True, answer.summary[:160]


async def draft_case(case) -> tuple[bool | None, bool, str]:
    from backend.coverage_gaps import detect
    from backend.test_drafts import draft
    from tests.test_drafting_eval import LIBS
    name, lib, risk, want = case
    specs, col = LIBS[lib]
    gaps = detect(risk, specs, col).gaps
    if not gaps:
        return None, True, "no gap: nothing for the model to draft"
    problems = []
    for g in gaps:
        d = await draft(g, use_model=True)
        if d.source.value != "model":
            problems.append(f"{g.area}: template used ({'; '.join(d.errors[:1]) or 'model draft rejected'})")
    return not problems, not problems, "; ".join(problems)[:160] or "model draft accepted"


def cases(task: str) -> list:
    if task == "classify":
        from tests.test_test_agent_eval import CLASSIFY
        return CLASSIFY
    if task == "report":
        from tests.test_report_eval import TICKET
        return TICKET
    from tests.test_drafting_eval import CASES
    return CASES


async def run(task: str, model: str) -> dict:
    os.environ[f"{task.upper()}_MODELS"] = model
    if task == "report":
        os.environ["CLASSIFY_MODELS"] = model  # unused (no judge here), but keeps every call on the model under test
    score = {"classify": classify_case, "report": report_case, "draft": draft_case}[task]
    rows, times, started = [], [], time.perf_counter()
    real, litellm.acompletion = litellm.acompletion, paced(litellm.acompletion, times)
    try:
        await score_all(task, score, rows)
    finally:
        litellm.acompletion = real
    scored = [r for r in rows if r["right"] is not None]
    return {"model": model, "cases": len(rows), "scored": len(scored), "right": sum(bool(r["right"]) for r in scored),
            "valid": sum(r["valid"] for r in rows), "seconds": round(time.perf_counter() - started, 1), "calls": len(times),
            "seconds_per_call": round(sum(times) / len(times), 1) if times else None, "date": time.strftime("%Y-%m-%d"), "rows": rows}


async def score_all(task: str, score, rows: list[dict]) -> None:
    for case in cases(task):
        t = time.perf_counter()
        try:
            right, valid, note = await score(case)
        except Exception as exc:  # one broken case must not lose the rest of the run
            right, valid, note = False, False, f"{type(exc).__name__}: {str(exc)[:140]}"
        rows.append({"case": case[0], "right": right, "valid": valid, "seconds": round(time.perf_counter() - t, 1), "note": note})
        print(f"  {'ok ' if right else '-- ' if right is None else 'NO '} {case[0]}: {note[:90]}", flush=True)


def main() -> None:
    task, models = sys.argv[1], sys.argv[2:]
    assert task in TASKS and models, f"usage: model_eval.py {'|'.join(TASKS)} <model> [model ...]"
    for key, value in dotenv_values(os.getenv("ENV_FILE") or ROOT / ".env").items():  # provider keys only, never DATABASE_URL
        if key in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY") and value:  # here, not on import: tests keep blank keys
            os.environ[key] = value
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{task}.json"
    results = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for model in models:
        print(f"{task} / {model}", flush=True)
        try:
            r = asyncio.run(run(task, model))
        except DailyLimit as exc:
            print(f"  stopped, nothing saved for {model}: {exc}", flush=True)
            continue
        results[model] = r
        path.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"  => {r['right']}/{r['scored']} right, {r['valid']}/{r['cases']} valid, {r['calls']} calls, {r['seconds_per_call']} s each", flush=True)


if __name__ == "__main__":
    main()
