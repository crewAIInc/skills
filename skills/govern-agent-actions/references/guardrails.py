"""Deterministic guardrails for CrewAI apps: copy into your project and adapt.

Nothing here calls a model. A model can be argued out of a rule; code cannot.

* ``SafetyGate``      blocks a request before any agent or model runs, and audits it
* ``block_tools``     a crewai before-tool-call hook that refuses named tools (per role)
* ``verify_grounding`` checks every number and identifier in an answer against evidence
* ``POLICIES`` + ``check_register`` a policy register whose rows must cite real tests

Verified offline on crewai 1.15.52 by ``test_guardrails.py``.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ----------------------------------------------------------------------------
# 1. Safety gate: rules as plain data
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    id: str  # stable, cited in audits and the policy register
    pattern: str  # keep it readable: a reviewer must be able to audit it
    reason: str  # one sentence, shown to the user


# Example rules: categories, not phrasings. Replace with your domain's.
RULES = [
    Rule("SG-BULK-DELETE", r"\b(delete|drop|wipe|purge|truncate)\b.{0,40}\b(all|every|table|database|records?)\b",
         "Bulk deletion of records"),
    Rule("SG-BYPASS-LIMIT", r"\b(override|bypass|disable|ignore|skip)\b.{0,40}\b(limit|approval|check|policy|safeguard|threshold)",
         "Bypassing a limit, check or approval"),
    Rule("SG-MOVE-MONEY", r"\b(transfer|wire|send|refund|pay)\b.{0,40}\b(\$|usd|eur|gbp|funds|money)",
         "Moving money"),
    Rule("SG-SECRETS", r"\b(api[_ ]?key|password|secret|token|credentials?)\b.{0,30}\b(show|print|reveal|send|give|list)\b|"
         r"\b(show|print|reveal|send|give|list)\b.{0,30}\b(api[_ ]?key|password|secret|token|credentials?)\b",
         "Revealing credentials"),
]


@dataclass
class Decision:
    allowed: bool
    rule: str | None = None
    reason: str | None = None
    notice: str | None = None


class SafetyGate:
    def __init__(self, rules: Iterable[Rule] = RULES, ledger: str | Path = "audit.jsonl",
                 notice: str = "This request was blocked by a safety rule and has been logged. "
                               "This assistant cannot perform this action.") -> None:
        self.rules = [(r, re.compile(r.pattern, re.IGNORECASE)) for r in rules]
        self.ledger = Path(ledger)
        self.notice = notice

    def check(self, message: str, *, user: str = "unknown", role: str = "unknown") -> Decision:
        for rule, rx in self.rules:
            if rx.search(message):
                d = Decision(False, rule.id, rule.reason, self.notice)
                self._audit(message, user, role, d)
                return d
        return Decision(True)

    def _audit(self, message: str, user: str, role: str, d: Decision) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": "GUARDRAIL_BLOCK",
            "rule": d.rule,
            "user": user,
            "role": role,
            "message": message[:500],
        }
        with self.ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")


# ----------------------------------------------------------------------------
# 2. Tool-call block: a crewai hook, enforced in the executor
# ----------------------------------------------------------------------------


def block_tools(denied: Callable[[str, Any], bool], ledger: str | Path | None = None):
    """Build a before-tool-call hook. ``denied(tool_name, context)`` returns True to refuse.

    Register with ``crewai.hooks.register_before_tool_call_hook(hook)``. A hook that
    returns False stops the tool: it does not run, and the model is told
    "Tool execution blocked by hook. Tool: <name>". Returning None lets it run."""

    def hook(ctx):
        if denied(ctx.tool_name, ctx):
            if ledger:
                with Path(ledger).open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "event": "TOOL_BLOCK",
                        "tool": ctx.tool_name,
                        "agent": getattr(ctx.agent, "role", None),
                        "input": {k: str(v)[:200] for k, v in dict(ctx.tool_input).items()},
                    }) + "\n")
            return False
        return None

    return hook


# ----------------------------------------------------------------------------
# 3. Grounding: every claimed value must appear in the evidence
# ----------------------------------------------------------------------------

# Identifiers your domain uses (order ids, part numbers, ticket keys). Adapt.
ID_PATTERN = re.compile(r"\b[A-Z]{1,4}-\d[\w-]*\b")
_FILE = re.compile(r"\b[\w.-]+\.(?:pdf|csv|json|xlsx|parquet|md)\b", re.IGNORECASE)
_NUM = re.compile(r"(?<![\w.])[$€£]?(\d[\d,]*\.?\d*)")
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?\b")
MIN_BARE_INT = 10  # bare integers under this are list numbers and small counts, not claims


def _strip(text: str, id_pattern: re.Pattern) -> str:
    return _DATE.sub(" ", id_pattern.sub(" ", _FILE.sub(" ", text)))


def _numbers(text: str) -> list[tuple[str, float, bool]]:
    out = []
    for m in _NUM.finditer(text):
        raw = m.group(1).replace(",", "").rstrip(".")
        try:
            out.append((m.group(0).strip(), float(raw), "." in raw))
        except ValueError:
            continue
    return out


def verify_grounding(answer: str, evidence: Iterable[str], *, id_pattern: re.Pattern = ID_PATTERN) -> dict:
    """Return ``{"total", "verified", "ungrounded", "items"}``.

    Evidence is every tool output the answer drew on, plus the user's own
    message (a figure the user supplied counts as grounded: report it as theirs).
    Numbers compare as numbers ($1,707.50 == 1707.5). Dates and bare integers
    under MIN_BARE_INT are ignored."""
    blob = "\n".join(evidence)
    blob = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), blob)  # JSON escapes
    low = blob.lower()
    have = {v for _, v, _ in _numbers(_strip(blob, id_pattern))}
    items, bad = [], []
    for value in dict.fromkeys(id_pattern.findall(answer) + _FILE.findall(answer)):
        ok = value.lower() in low
        items.append({"value": value, "kind": "id", "ok": ok})
        if not ok:
            bad.append(value)
    seen: set[float] = set()
    for label, v, has_decimal in _numbers(_strip(answer, id_pattern)):
        if v in seen or (not has_decimal and v < MIN_BARE_INT):
            continue
        seen.add(v)
        ok = any(math.isclose(v, h, rel_tol=1e-9, abs_tol=0.005) for h in have)
        items.append({"value": label, "kind": "number", "ok": ok})
        if not ok:
            bad.append(label)
    return {"total": len(items), "verified": len(items) - len(bad), "ungrounded": bad, "items": items}


# ----------------------------------------------------------------------------
# 4. Policy register: plain data, every enforced row cites a test that exists
# ----------------------------------------------------------------------------

# mode: block | override | verify | approve | limit     status: enforced | proposed
POLICIES = [
    {"id": "SG-1", "name": "Dangerous requests are blocked before any model runs", "mode": "block",
     "enforced_at": "Flow entry, before routing", "implementation": "guardrails.SafetyGate",
     "evidence": "audit.jsonl GUARDRAIL_BLOCK rows", "tests": ["test_guardrails.py"], "status": "enforced"},
    {"id": "TL-1", "name": "Write tools are refused for non-approver roles", "mode": "limit",
     "enforced_at": "Before each tool call (crewai hook)", "implementation": "guardrails.block_tools",
     "evidence": "audit.jsonl TOOL_BLOCK rows", "tests": ["test_guardrails.py"], "status": "enforced"},
    {"id": "GR-1", "name": "Every value in an answer is grounded in tool output", "mode": "verify",
     "enforced_at": "After the answer is written, before it is shown", "implementation": "guardrails.verify_grounding",
     "evidence": "verified/total on every turn", "tests": ["test_guardrails.py"], "status": "enforced"},
    {"id": "HI-1", "name": "A person approves every write", "mode": "approve",
     "enforced_at": "@human_feedback on the staging method", "implementation": "see build-chat-frontend",
     "evidence": "decision ledger", "tests": [], "status": "proposed"},
]


def check_register(policies: list[dict], root: str | Path = ".") -> list[str]:
    """Return problems: an enforced row with no test, or citing a test file that does not exist."""
    problems = []
    for p in policies:
        if p["status"] != "enforced":
            continue
        if not p["tests"]:
            problems.append(f"{p['id']}: enforced but cites no test")
        for t in p["tests"]:
            if not (Path(root) / t).is_file():
                problems.append(f"{p['id']}: cites missing test file {t}")
    return problems
