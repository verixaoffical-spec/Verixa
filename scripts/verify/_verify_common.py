"""Shared helpers for the verification scripts written from T-047 on: one check() line per criterion, unit test modules
run in the project's .venv, ruff and mypy on the touched files. The runner (run.py) decides PASS from the exit code."""
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ.setdefault("AGENT_TRACE_CONSOLE", "0")
PY = next((str(ROOT / p) for p in (".venv/Scripts/python.exe", ".venv/bin/python") if (ROOT / p).exists()), sys.executable)
if os.path.normcase(os.path.abspath(sys.executable)) != os.path.normcase(PY):  # run.py uses the system python
    sys.exit(subprocess.run([PY, os.path.abspath(sys.argv[0]), *sys.argv[1:]]).returncode)
fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(("ok   " if ok else "FAIL ") + name + (f" - {detail}" if detail and not ok else ""))
    if not ok:
        fails.append(name)
    return ok


def unit(*modules: str, at_least: int = 1, label: str = "") -> None:
    r = subprocess.run([PY, "-m", "unittest", *modules], cwd=ROOT, capture_output=True, text=True, timeout=1800)
    ran = re.search(r"Ran (\d+) tests", r.stderr or "")
    n = int(ran.group(1)) if ran else 0
    check(f"{label or ', '.join(modules)}: {n} tests pass", r.returncode == 0 and n >= at_least, (r.stderr or "")[-900:])


def lint(files: list[str], typed: list[str]) -> None:
    r = subprocess.run([PY, "-m", "ruff", "check", *files], cwd=ROOT, capture_output=True, text=True, timeout=300)
    check("ruff is clean on the new and changed files", r.returncode == 0, r.stdout[-400:])
    r = subprocess.run([PY, "-m", "mypy", *typed], cwd=ROOT, capture_output=True, text=True, timeout=900)
    check("mypy is clean on the new and changed files", r.returncode == 0, r.stdout[-400:])


def fernway() -> tuple[dict[str, str], tuple[str, str]]:
    """The real Fernway Test Library (T-087): its Playwright specs and Postman collection."""
    specs = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "staging/startup/tests/playwright").glob("*.spec.ts"))}
    col = ROOT / "staging/startup/tests/postman/fernway.postman_collection.json"
    return specs, (col.name, col.read_text(encoding="utf-8"))


def done() -> None:
    print(f"\n{'PASS' if not fails else 'FAIL'}: {len(fails)} failed" + (f" ({', '.join(fails)})" if fails else ""))
    sys.exit(1 if fails else 0)
