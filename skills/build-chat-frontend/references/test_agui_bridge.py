"""Offline tests for agui_bridge.py (no network, no API key).

Put agui_bridge.py and the test-crewai-project skill's references/stub_llm.py
next to this file, then:

    pip install "crewai==1.15.52" ag-ui-protocol pytest
    pytest -q test_agui_bridge.py
"""

import os

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ.pop(key, None)

from ag_ui.core import EventType
from ag_ui.encoder import EventEncoder
from crewai import Agent
from crewai.events.event_bus import crewai_event_bus
from crewai.events.types.llm_events import LLMStreamChunkEvent
from crewai.flow import (
    ConversationConfig,
    ConversationState,
    Flow,
    HumanFeedbackPending,
    PendingFeedbackContext,
    human_feedback,
    listen,
    start,
)
from crewai.flow.persistence import SQLiteFlowPersistence
from crewai.tools import tool

from agui_bridge import (
    AguiTranslator,
    parse_utc,
    resume_flow,
    run_flow_until_decision,
    stream_conversational_turn,
)
from stub_llm import StubLLM, tool_call

WRITES: list[dict] = []


@tool("lookup_order")
def lookup_order(order_id: str) -> str:
    """Look up an order by id."""
    return '{"order_id": "A-17", "status": "shipped", "eta_days": 2}'


class StreamingStub(StubLLM):
    """Stub that also emits the chunk events a streaming provider would."""

    def call(self, messages, *args, **kwargs):
        out = super().call(messages, *args, **kwargs)
        if isinstance(out, str) and "Action:" not in out:
            for word in out.split(" "):
                crewai_event_bus.emit(self, LLMStreamChunkEvent(chunk=word + " ", call_id="c1"))
        return out


def make_support_flow(llm):
    @ConversationConfig(system_prompt="", trace_scope="turn")
    class SupportFlow(Flow[ConversationState]):
        def route_turn(self, context):
            return "ORDER" if "order" in (self.state.current_user_message or "").lower() else "end"

        @listen("ORDER")
        def handle_order(self) -> str:
            """Order status questions."""
            agent = Agent(
                role="Support agent",
                goal="Answer order questions",
                backstory="Precise.",
                tools=[lookup_order],
                llm=llm,
                max_iter=3,
            )
            return agent.kickoff(self.state.current_user_message).raw

    return SupportFlow()


def types(events):
    return [e.type for e in events]


def test_conversational_turn_maps_tools_steps_and_reply():
    llm = StubLLM(responses=[tool_call("lookup_order", {"order_id": "A-17"}), "Order A-17 has shipped."])
    events = list(stream_conversational_turn(make_support_flow(llm), "Where is order A-17?", thread_id="t1", run_id="r1"))
    t = types(events)
    assert t[0] == EventType.RUN_STARTED and t[-1] == EventType.RUN_FINISHED
    assert EventType.STEP_STARTED in t and EventType.STEP_FINISHED in t
    start = t.index(EventType.TOOL_CALL_START)
    assert t[start : start + 3] == [EventType.TOOL_CALL_START, EventType.TOOL_CALL_ARGS, EventType.TOOL_CALL_END]
    result = next(e for e in events if e.type == EventType.TOOL_CALL_RESULT)
    call = next(e for e in events if e.type == EventType.TOOL_CALL_START)
    assert result.tool_call_id == call.tool_call_id and "shipped" in result.content
    # the stub did not stream, so the final reply is sent as one message
    text = "".join(e.delta for e in events if e.type == EventType.TEXT_MESSAGE_CONTENT)
    assert text == "Order A-17 has shipped."


def test_streamed_tokens_are_not_sent_twice():
    llm = StreamingStub(responses=["Order A-17 has shipped."])
    flow = make_support_flow(llm)
    events = list(stream_conversational_turn(flow, "order A-17?", thread_id="t2", run_id="r2"))
    starts = [e for e in events if e.type == EventType.TEXT_MESSAGE_START]
    text = "".join(e.delta for e in events if e.type == EventType.TEXT_MESSAGE_CONTENT)
    deltas = [e for e in events if e.type == EventType.TEXT_MESSAGE_CONTENT]
    assert len(starts) == 1
    assert len(deltas) > 1  # arrived as streamed chunks, not as the one-piece fallback
    assert text.strip() == "Order A-17 has shipped."


def test_every_event_encodes_as_sse():
    llm = StubLLM(responses=["ok"])
    enc = EventEncoder()
    for e in stream_conversational_turn(make_support_flow(llm), "order?", thread_id="t3", run_id="r3"):
        frame = enc.encode(e)
        assert frame.startswith("data: ") and frame.endswith("\n\n")


def test_amp_dict_frames_and_naive_utc():
    tr = AguiTranslator("t4", "r4", answer_agent="Writer")
    out = []
    for f in [
        {"type": "token", "data": {"content": "draft from researcher", "agent_role": "Researcher"}},
        {"type": "token", "data": {"content": "Hello", "agent_role": "Writer"}},
        {"type": "tool_usage_started", "data": {"tool_name": "search", "tool_args": {"q": "x"}, "agent_role": "Writer"}},
        {"type": "tool_usage_finished", "data": {"tool_name": "search", "output": "found", "agent_role": "Writer"}},
        {"type": "turn_completed", "data": {}},
    ]:
        out += tr.frame(f)
    out += tr.finish("Hello")
    assert tr.streamed_text == "Hello"  # the Researcher's tokens were filtered out
    assert types(out).count(EventType.TEXT_MESSAGE_START) == 1  # final reply not repeated
    assert parse_utc("2026-12-08T14:00:00").utcoffset().total_seconds() == 0


class Pause:
    def request_feedback(self, context: PendingFeedbackContext, flow) -> str:
        raise HumanFeedbackPending(context=context)


class OrderFlow(Flow):
    @start()
    @human_feedback(
        message="Place this order?",
        emit=["rejected", "approved"],
        llm="openai/gpt-4o-mini",
        default_outcome="rejected",
        provider=Pause(),
    )
    def stage(self):
        return {"sku": "X-1", "qty": 2}

    @listen("approved")
    def write(self, result):
        WRITES.append(result.output)
        return "Order placed."

    @listen("rejected")
    def drop(self, result):
        return "Order cancelled."


def _interrupt(events):
    finished = events[-1]
    assert finished.type == EventType.RUN_FINISHED and finished.outcome.type == "interrupt"
    return finished.outcome.interrupts[0]


def test_approval_interrupt_then_resolved_writes_once(tmp_path):
    WRITES.clear()
    db = str(tmp_path / "hitl.db")
    events = list(run_flow_until_decision(OrderFlow(persistence=SQLiteFlowPersistence(db)), thread_id="t5", run_id="r5"))
    intr = _interrupt(events)
    assert intr.metadata["choices"] == ["rejected", "approved"] and intr.metadata["proposal"] == {"sku": "X-1", "qty": 2}
    assert WRITES == []  # nothing written before the decision
    entry = {"interrupt_id": intr.id, "status": "resolved", "payload": {"decision": "approved"}}
    done = list(resume_flow(OrderFlow, SQLiteFlowPersistence(db), entry, thread_id="t5", run_id="r6"))
    assert "Order placed." in "".join(e.delta for e in done if e.type == EventType.TEXT_MESSAGE_CONTENT)
    assert WRITES == [{"sku": "X-1", "qty": 2}]


def test_cancelled_takes_default_outcome_without_llm(tmp_path):
    WRITES.clear()
    db = str(tmp_path / "hitl.db")
    intr = _interrupt(list(run_flow_until_decision(OrderFlow(persistence=SQLiteFlowPersistence(db)), thread_id="t6", run_id="r7")))
    done = list(resume_flow(OrderFlow, SQLiteFlowPersistence(db), {"interrupt_id": intr.id, "status": "cancelled"}, thread_id="t6", run_id="r8"))
    assert "Order cancelled." in "".join(e.delta for e in done if e.type == EventType.TEXT_MESSAGE_CONTENT)
    assert WRITES == []
