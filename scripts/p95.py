"""Hardening 31: p50, p95 and count per route from JSON log lines (LOG_FORMAT=json, logger verixa.http).

    python -m uvicorn backend.main:app 2>&1 | tee server.log      then      python scripts/p95.py server.log
"""
import json
import math
import sys
from collections import defaultdict


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]  # nearest rank


def summary(lines) -> dict[str, tuple[int, float, float]]:
    times: dict[str, list[float]] = defaultdict(list)
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("logger") == "verixa.http" and "ms" in row:
            times[f"{row['method']} {row['route']}"].append(float(row["ms"]))
    return {k: (len(v), percentile(v, 50), percentile(v, 95)) for k, v in sorted(times.items())}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", errors="replace") if len(sys.argv) > 1 else sys.stdin as f:
        print(f"{'route':50} {'count':>7} {'p50 ms':>9} {'p95 ms':>9}")
        for route, (n, p50, p95) in summary(f).items():
            print(f"{route[:50]:50} {n:>7} {p50:>9} {p95:>9}")
