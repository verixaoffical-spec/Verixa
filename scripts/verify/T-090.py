"""T-090 Final model choice per agent from eval results.

Asserts:
  1. Every chain in backend/llm/config.yaml starts with the model that scored best on that task in the evals of
     scripts/model_eval/ (ties go to the smaller, cheaper model, except the report, which keeps the larger as planned),
     and the first model of each scored task got at least 90% right.
  2. No chain lists a model that was never scored and has no free access (OpenRouter), or one the provider removed.
  3. Gemini Flash is last in every chain (its free tier may train on inputs, MODELS.md).
  4. MODELS.md records the final choice, and DECISIONS.md has D-029.
  5. tests/test_model_eval.py passes (the eval script scores right and wrong answers as expected).
  Negative: the old draft chain (Qwen3 Coder first) and a chain with 20B first for drafting both fail check 1 or 2.
"""
import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
py = next((str(ROOT / p) for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (ROOT / p).exists()), sys.executable)
SCORED = {"classify": "classify", "select": "classify", "draft": "draft", "report": "report"}  # task -> eval file
LARGER_FIRST = {"report"}
fails: list[str] = []


def ok(name: str, good: bool, detail: str = "") -> None:
    print(("ok   " if good else "FAIL ") + name + (f": {detail}" if detail else ""))
    if not good:
        fails.append(name)


def score(results: dict, model: str) -> float:
    r = results.get(model)
    return r["right"] / r["scored"] if r and r["scored"] else -1.0


def problems(chains: dict, evals: dict) -> list[str]:
    out = []
    for task, chain in chains.items():
        if any(m.startswith("openrouter/") for m in chain):
            out.append(f"{task}: lists an OpenRouter model (never scored, no free access)")
        if not chain[-1].startswith("gemini/"):
            out.append(f"{task}: Gemini is not last")
        if task not in SCORED:
            continue
        results = evals[SCORED[task]]
        first = chain[0]
        best = max(score(results, m) for m in results)
        if score(results, first) < best:
            out.append(f"{task}: {first} scored {score(results, first):.2f}, the best scored {best:.2f}")
        tied = sorted((m for m in results if score(results, m) == best), key=lambda m: "120b" in m,
                      reverse=task in LARGER_FIRST)
        if score(results, first) == best and first != tied[0]:
            out.append(f"{task}: on a tie {tied[0]} goes first")
        if score(results, first) < 0.9:
            out.append(f"{task}: {first} got under 90% right")
    return out


chains = yaml.safe_load((ROOT / "backend/llm/config.yaml").read_text(encoding="utf-8"))["chains"]
evals = {t: json.loads((ROOT / f"scripts/model_eval/{t}.json").read_text(encoding="utf-8")) for t in set(SCORED.values())}
found = problems(chains, evals)
ok("each chain starts with its best-scoring model, Gemini last, no unscored OpenRouter model", not found, "; ".join(found))
ok("analysis also starts with a model scored by the agent eval",
   chains["analysis"][0].split("/")[-1] in {p.stem.removeprefix("analysis-") for p in (ROOT / "scripts/model_eval").glob("analysis-*.md")})

models = (ROOT / "docs/MODELS.md").read_text(encoding="utf-8")
ok("MODELS.md records the final choice", "Status: decided 2026-12-25 (T-090, D-029)" in models and "NOT FINAL" not in models)
ok("DECISIONS.md has D-029", "### D-029 " in (ROOT / "docs/DECISIONS.md").read_text(encoding="utf-8"))

r = subprocess.run([py, "-m", "unittest", "tests.test_model_eval"], cwd=ROOT, capture_output=True, text=True, timeout=600)
ok("the eval script scores right and wrong answers as expected", r.returncode == 0, r.stderr.strip().splitlines()[-1])

old_draft = {"draft": ["openrouter/qwen/qwen3-coder", "groq/openai/gpt-oss-120b", "gemini/gemini-3.5-flash"]}
small_draft = {"draft": ["groq/openai/gpt-oss-20b", "groq/openai/gpt-oss-120b", "gemini/gemini-3.5-flash"]}
ok("negative: the old draft chain is refused", bool(problems(old_draft, evals)))
ok("negative: 20B first for drafting is refused", bool(problems(small_draft, evals)))

print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
sys.exit(1 if fails else 0)
