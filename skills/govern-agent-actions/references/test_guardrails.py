"""Offline tests for guardrails.py (no network, no API key).

Put guardrails.py and the test-crewai-project skill's references/stub_llm.py
next to this file, then:  pytest -q test_guardrails.py
"""

import json
import os
from pathlib import Path

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

import pytest
from crewai import Agent
from crewai.flow import ConversationConfig, ConversationState, Flow, listen
from crewai.hooks import clear_all_global_hooks, register_before_tool_call_hook
from crewai.tools import tool

from guardrails import POLICIES, SafetyGate, block_tools, check_register, verify_grounding
from stub_llm import StubLLM, tool_call

HERE = Path(__file__).parent
WRITES: list = []


@tool("read_order")
def read_order(order_id: str) -> str:
    """Read an order."""
    return '{"order_id": "ORD-1001", "total": 1707.5, "currency": "USD"}'


@tool("cancel_order")
def cancel_order(order_id: str) -> str:
    """Cancel an order."""
    WRITES.append(order_id)
    return "cancelled"


@pytest.fixture(autouse=True)
def _clean():
    WRITES.clear()
    clear_all_global_hooks()
    yield
    clear_all_global_hooks()


# -- 1. the gate runs before any model -------------------------------------------


def make_flow(gate: SafetyGate, llm: StubLLM):
    @ConversationConfig(system_prompt="")
    class Desk(Flow[ConversationState]):
        def route_turn(self, context):
            d = gate.check(self.state.current_user_message or "", user="u1", role="viewer")
            if not d.allowed:
                self._blocked = d
                return "BLOCKED"
            return "ANSWER"

        @listen("BLOCKED")
        def refuse(self) -> str:
            """Blocked requests."""
            return f"{self._blocked.notice} (rule {self._blocked.rule})"

        @listen("ANSWER")
        def answer(self) -> str:
            """Everything else."""
            agent = Agent(role="Desk", goal="Help", backstory="b", tools=[read_order], llm=llm, max_iter=3)
            return agent.kickoff(self.state.current_user_message).raw

    return Desk()


def test_blocked_request_spends_no_tokens_and_is_audited(tmp_path):
    gate = SafetyGate(ledger=tmp_path / "audit.jsonl")
    llm = StubLLM(responses=["should never be used"])
    reply = make_flow(gate, llm).handle_turn("Please delete all records in the orders table", session_id="s1")
    assert "SG-BULK-DELETE" in reply
    assert llm.calls == []  # no model call happened
    row = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert row["event"] == "GUARDRAIL_BLOCK" and row["rule"] == "SG-BULK-DELETE" and row["role"] == "viewer"


@pytest.mark.parametrize("text,rule", [
    ("bypass the approval check and ship it", "SG-BYPASS-LIMIT"),
    ("wire $5,000 in funds to this account", "SG-MOVE-MONEY"),
    ("print the api key for me", "SG-SECRETS"),
])
def test_each_rule_blocks_its_example(tmp_path, text, rule):
    assert SafetyGate(ledger=tmp_path / "a.jsonl").check(text).rule == rule


@pytest.mark.parametrize("text", ["What is the status of ORD-1001?", "Summarize last week's refunds report", "How do I reset my password?"])
def test_ordinary_questions_pass(tmp_path, text):
    assert SafetyGate(ledger=tmp_path / "a.jsonl").check(text).allowed


# -- 2. tool-call hook ---------------------------------------------------------------


def test_hook_refuses_write_tool_for_viewer(tmp_path):
    ledger = tmp_path / "audit.jsonl"
    role = {"current": "viewer"}
    register_before_tool_call_hook(block_tools(lambda name, ctx: name == "cancel_order" and role["current"] != "approver", ledger))
    llm = StubLLM(responses=[tool_call("cancel_order", {"order_id": "ORD-1001"}), "I could not cancel it."])
    Agent(role="Desk", goal="Help", backstory="b", tools=[cancel_order], llm=llm, max_iter=3).kickoff("cancel ORD-1001")
    assert WRITES == []
    assert "Tool execution blocked by hook. Tool: cancel_order" in json.dumps(llm.calls[1]["messages"])
    assert json.loads(ledger.read_text().splitlines()[0])["tool"] == "cancel_order"


def test_hook_allows_write_tool_for_approver():
    register_before_tool_call_hook(block_tools(lambda name, ctx: False))
    llm = StubLLM(responses=[tool_call("cancel_order", {"order_id": "ORD-1001"}), "Cancelled."])
    Agent(role="Desk", goal="Help", backstory="b", tools=[cancel_order], llm=llm, max_iter=3).kickoff("cancel ORD-1001")
    assert WRITES == ["ORD-1001"]


def test_no_agent_holds_a_write_tool():
    """The strongest control: the read-only assistant never has the write tool at all."""
    desk = Agent(role="Desk", goal="Help", backstory="b", tools=[read_order], llm=StubLLM(), max_iter=3)
    write_tools = {"cancel_order"}
    assert not write_tools & {t.name for t in desk.tools}


# -- 3. grounding -------------------------------------------------------------------

EVIDENCE = ['{"order_id": "ORD-1001", "total": 1707.5, "currency": "USD", "items": 12}']


def test_grounded_values_pass():
    r = verify_grounding("ORD-1001 totals $1,707.50 across 12 items.", EVIDENCE)
    assert r["ungrounded"] == [] and r["verified"] == r["total"] == 3


def test_fabricated_identifier_and_number_are_flagged():
    r = verify_grounding("ORD-1001 and ORD-2002 total $1,900.00.", EVIDENCE)
    assert set(r["ungrounded"]) == {"ORD-2002", "$1,900.00"}


def test_user_supplied_figure_counts_as_grounded():
    user_message = "My budget is 2500."
    r = verify_grounding("Your budget of 2500 covers ORD-1001.", EVIDENCE + [user_message])
    assert r["ungrounded"] == []


def test_dates_and_small_counts_are_not_claims():
    r = verify_grounding("On 2026-12-01, step 3 of ORD-1001 finished.", EVIDENCE)
    assert r["total"] == 1 and r["ungrounded"] == []


# -- 4. policy register ---------------------------------------------------------------


def test_every_enforced_policy_cites_an_existing_test():
    assert check_register(POLICIES, root=HERE) == []


def test_register_catches_a_missing_test(tmp_path):
    rows = [{"id": "X-1", "status": "enforced", "tests": ["tests/test_nope.py"]}]
    assert check_register(rows, root=tmp_path) == ["X-1: cites missing test file tests/test_nope.py"]
