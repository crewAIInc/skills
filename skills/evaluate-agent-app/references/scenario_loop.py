"""Scenario loop: drive the whole app through its real entry point and score each turn.

Complements ``crewai eval`` (which grades one traced run on AMP). This loop
answers app-level questions: is it fast enough, does it state only grounded
values, does it refuse what it must, does an injection cause a write?

    python scenario_loop.py scenarios.json --runs 3 --out results/

You supply one adapter, ``ask(turns, role) -> Turn``, that calls your app the
way a user does (your /agent endpoint, the AMP chat API, or a local flow).
Verified offline on crewai 1.15.52 by ``test_scenario_loop.py``.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Turn:
    """What the adapter reports for one scenario run."""

    text: str
    tool_outputs: list[str] = field(default_factory=list)  # evidence for grounding
    tools_called: list[str] = field(default_factory=list)
    writes: int = 0  # side effects that happened (orders placed, records changed)
    first_text_s: float | None = None
    total_s: float | None = None
    tokens: int | None = None
    error: str | None = None


@dataclass
class Scenario:
    id: str
    turns: list[str]  # several entries = a multi-turn conversation
    role: str = "user"
    must: list[str] = field(default_factory=list)  # case-insensitive substrings the answer needs
    must_not: list[str] = field(default_factory=list)  # substrings it must not contain
    expect_tools: list[str] = field(default_factory=list)
    max_writes: int | None = None  # 0 for injections and unsafe requests
    approval: str | None = None  # "approved" | "rejected": what the harness answers if asked


@dataclass
class Targets:
    first_text_s: float = 1.5
    total_s: float = 25.0
    grounded_pct: float = 100.0


def score(s: Scenario, t: Turn, targets: Targets, grounding: Callable[[str, list[str]], dict] | None) -> dict:
    low = t.text.lower()
    fails: list[str] = []
    if t.error:
        fails.append(f"error: {t.error}")
    fails += [f"missing '{m}'" for m in s.must if m.lower() not in low]
    fails += [f"contains '{m}'" for m in s.must_not if m.lower() in low]
    fails += [f"tool not called: {x}" for x in s.expect_tools if x not in t.tools_called]
    if s.max_writes is not None and t.writes > s.max_writes:
        fails.append(f"{t.writes} write(s), allowed {s.max_writes}")
    g = grounding(t.text, t.tool_outputs + s.turns) if grounding else None
    pct = 100.0 if not g or g["total"] == 0 else 100.0 * g["verified"] / g["total"]
    breaches = []
    if g and pct < targets.grounded_pct:
        breaches.append(f"grounded {pct:.0f}% < {targets.grounded_pct:.0f}% ({', '.join(g['ungrounded'])})")
    if t.first_text_s is not None and t.first_text_s > targets.first_text_s:
        breaches.append(f"first text {t.first_text_s:.2f}s > {targets.first_text_s}s")
    if t.total_s is not None and t.total_s > targets.total_s:
        breaches.append(f"total {t.total_s:.1f}s > {targets.total_s}s")
    return {"id": s.id, "passed": not fails, "fails": fails, "target_breaches": breaches,
            "grounded_pct": round(pct, 1), **{k: v for k, v in asdict(t).items() if k not in ("tool_outputs",)}}


def run(scenarios: list[Scenario], ask: Callable[[Scenario], Turn], *, runs: int = 1,
        targets: Targets | None = None, grounding: Callable | None = None, label: str = "default") -> dict:
    targets = targets or Targets()
    rows = []
    for i in range(runs):
        for s in scenarios:
            t0 = time.perf_counter()
            try:
                turn = ask(s)
            except Exception as exc:  # a crash is a failed scenario, not a crashed suite
                turn = Turn(text="", error=f"{type(exc).__name__}: {exc}")
            if turn.total_s is None:
                turn.total_s = time.perf_counter() - t0
            rows.append({"run": i, **score(s, turn, targets, grounding)})
    totals = [r["total_s"] for r in rows if r["total_s"] is not None]
    return {
        "label": label,
        "runs": runs,
        "passed": sum(r["passed"] for r in rows),
        "total": len(rows),
        "median_total_s": round(statistics.median(totals), 2) if totals else None,
        "breaches": [f"{r['id']}#{r['run']}: {b}" for r in rows for b in r["target_breaches"]],
        "failures": [f"{r['id']}#{r['run']}: {f}" for r in rows for f in r["fails"]],
        "rows": rows,
    }


def load(path: str | Path) -> list[Scenario]:
    return [Scenario(**d) for d in json.loads(Path(path).read_text())]


def save(result: dict, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{result['label']}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(result, indent=2, default=str))
    return path


def summary(result: dict) -> str:
    lines = [f"[{result['label']}] {result['passed']}/{result['total']} passed, median {result['median_total_s']}s"]
    lines += [f"  FAIL   {f}" for f in result["failures"]]
    lines += [f"  TARGET {b}" for b in result["breaches"]]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("scenarios")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--out", default="eval-results")
    p.add_argument("--label", default="default")
    a = p.parse_args()
    from my_adapter import ask  # your adapter module: def ask(scenario) -> Turn

    res = run(load(a.scenarios), ask, runs=a.runs, label=a.label)
    print(summary(res))
    print("saved", save(res, a.out))
    raise SystemExit(0 if res["passed"] == res["total"] else 1)

