"""AG-UI bridge for CrewAI: turn CrewAI stream frames into AG-UI events.

Copy this file into your backend. It has no web framework dependency: your
endpoint (FastAPI, Starlette, Django...) iterates the generators below and
writes each event with ``ag_ui.encoder.EventEncoder``.

    pip install ag-ui-protocol        # tested with ag-ui-protocol 1.0.0

One translator handles both sources, because they share the frame shape
(``type``, ``data``, ``timestamp``):

* local:  ``Flow.stream_turn(...)`` yields ``crewai.types.streaming.StreamFrame``
* AMP:    ``GET /chat/{session_id}/stream/events`` sends the same fields as SSE
          JSON, plus a few platform aliases (``token``, ``turn_*``) handled below.

Human approval uses the AG-UI interrupt: a run that needs a decision ends with
``RUN_FINISHED`` whose ``outcome`` is ``{"type": "interrupt", ...}``; the
client's next run carries ``resume=[{"interrupt_id", "status", "payload"}]``.

Verified offline on crewai 1.15.52 + ag-ui-protocol 1.0.0 by
``test_agui_bridge.py`` (stub LLM, no network).
"""

from __future__ import annotations

import json
import uuid
from collections import defaultdict, deque
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from ag_ui.core import Interrupt, RunFinishedInterruptOutcome
from ag_ui.core import events as E

# Frame types that carry answer text. `llm_stream_chunk` is crewai's own event;
# `token` is what AMP's chat stream sends.
TEXT_FRAMES = {"llm_stream_chunk", "token"}
AGENT_START = {"agent_execution_started", "lite_agent_execution_started"}
AGENT_END = {"agent_execution_completed", "lite_agent_execution_completed"}


def _get(frame: Any, key: str, default: Any = None) -> Any:
    """Read a field from a StreamFrame (attribute) or an AMP SSE frame (dict)."""
    if isinstance(frame, dict):
        return frame.get(key, default)
    return getattr(frame, key, default)


def _as_json(value: Any) -> str:
    # tool_usage_started carries tool_args as a JSON string; tool_usage_finished as a dict.
    return value if isinstance(value, str) else json.dumps(value, default=str)


def parse_utc(ts: Any) -> datetime | None:
    """AMP sends timestamps without a zone; they are UTC. Never read them as local time."""
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class AguiTranslator:
    """Stateful translator for one AG-UI run (one user turn)."""

    def __init__(self, thread_id: str, run_id: str, *, answer_agent: str | None = None) -> None:
        self.thread_id = thread_id
        self.run_id = run_id
        # Stream text only from this agent role (None = every LLM text chunk).
        # A flow with several agents streams each agent's tokens; pick the one
        # that writes the user-facing answer, or the chat shows internal drafts.
        self.answer_agent = answer_agent
        self.streamed_text = ""
        self._message_id: str | None = None
        self._tool_ids: dict[tuple[str | None, str | None], deque[str]] = defaultdict(deque)

    # -- run lifecycle -----------------------------------------------------
    def start(self) -> list[E.BaseEvent]:
        return [E.RunStartedEvent(thread_id=self.thread_id, run_id=self.run_id)]

    def finish(self, reply: str | None = None) -> list[E.BaseEvent]:
        """Close the run. If no tokens streamed (common: the model did not stream,
        or AMP delivered chunks late), send the final reply as one message."""
        out = self._close_text()
        if reply and not self.streamed_text:
            out += self.message(reply)
        out.append(E.RunFinishedEvent(thread_id=self.thread_id, run_id=self.run_id))
        return out

    def interrupt(
        self,
        interrupt_id: str,
        message: str,
        *,
        metadata: dict[str, Any] | None = None,
        expires_at: datetime | None = None,
    ) -> list[E.BaseEvent]:
        """End the run waiting for a person. Do not block a worker thread waiting."""
        intr = Interrupt(
            id=interrupt_id,
            reason="human_approval",
            message=message,
            metadata=metadata or {},
            expires_at=expires_at.isoformat() if expires_at else None,
        )
        return self._close_text() + [
            E.RunFinishedEvent(
                thread_id=self.thread_id,
                run_id=self.run_id,
                outcome=RunFinishedInterruptOutcome(type="interrupt", interrupts=[intr]),
            )
        ]

    def error(self, message: str) -> list[E.BaseEvent]:
        return self._close_text() + [E.RunErrorEvent(message=message)]

    def message(self, text: str, chunk: int = 64) -> list[E.BaseEvent]:
        mid = f"msg-{uuid.uuid4().hex[:8]}"
        out: list[E.BaseEvent] = [E.TextMessageStartEvent(message_id=mid, role="assistant")]
        out += [E.TextMessageContentEvent(message_id=mid, delta=text[i : i + chunk]) for i in range(0, len(text), chunk)]
        out.append(E.TextMessageEndEvent(message_id=mid))
        return out

    # -- frames --------------------------------------------------------------
    def frame(self, frame: Any) -> list[E.BaseEvent]:
        """Translate one frame. Unknown frame types produce nothing."""
        ftype = _get(frame, "type", "")
        data = _get(frame, "data") or {}
        role = data.get("agent_role")

        if ftype in TEXT_FRAMES:
            piece = data.get("chunk") or data.get("content") or ""
            if not piece or data.get("tool_call"):
                return []  # tool-call argument streaming is not answer text
            if self.answer_agent and role and role != self.answer_agent:
                return []
            out: list[E.BaseEvent] = []
            if self._message_id is None:
                self._message_id = f"msg-{uuid.uuid4().hex[:8]}"
                out.append(E.TextMessageStartEvent(message_id=self._message_id, role="assistant"))
            self.streamed_text += piece
            out.append(E.TextMessageContentEvent(message_id=self._message_id, delta=piece))
            return out

        if ftype == "tool_usage_started":
            tid = f"tc-{uuid.uuid4().hex[:8]}"
            self._tool_ids[(role, data.get("tool_name"))].append(tid)
            return [
                E.ToolCallStartEvent(tool_call_id=tid, tool_call_name=data.get("tool_name") or "tool"),
                E.ToolCallArgsEvent(tool_call_id=tid, delta=_as_json(data.get("tool_args") or {})),
                E.ToolCallEndEvent(tool_call_id=tid),
            ]

        if ftype == "tool_usage_finished":
            queue = self._tool_ids.get((role, data.get("tool_name")))
            tid = queue.popleft() if queue else f"tc-{uuid.uuid4().hex[:8]}"
            return [
                E.ToolCallResultEvent(
                    message_id=f"tr-{tid}", tool_call_id=tid, content=str(data.get("output") or "")[:4000]
                )
            ]

        if ftype in AGENT_START or ftype in AGENT_END:
            name = role or (data.get("agent_info") or {}).get("role")
            if not name:
                return []
            cls = E.StepStartedEvent if ftype in AGENT_START else E.StepFinishedEvent
            return [cls(step_name=name)]

        if ftype == "conversation_route_selected":
            return [E.CustomEvent(name="route_selected", value={"route": data.get("route")})]

        return []

    def _close_text(self) -> list[E.BaseEvent]:
        if self._message_id is None:
            return []
        mid, self._message_id = self._message_id, None
        return [E.TextMessageEndEvent(message_id=mid)]


# -- local runners ---------------------------------------------------------------


def stream_conversational_turn(flow: Any, message: str, *, thread_id: str, run_id: str, **kw: Any) -> Iterator[E.BaseEvent]:
    """AG-UI events for one turn of a conversational Flow (``Flow.stream_turn``).

    ``thread_id`` is used as the conversation ``session_id``. One flow instance
    per thread; never run two turns of one session at once."""
    tr = AguiTranslator(thread_id, run_id, answer_agent=kw.pop("answer_agent", None))
    yield from tr.start()
    try:
        session = flow.stream_turn(message, session_id=thread_id, **kw)
        for frame in session:
            yield from tr.frame(frame)
        reply = session.result
    except Exception as exc:  # report, never leave the client hanging on an open stream
        yield from tr.error(f"{type(exc).__name__}: {exc}")
        return
    yield from tr.finish(reply if isinstance(reply, str) else str(reply))


def run_flow_until_decision(flow: Any, *, thread_id: str, run_id: str, inputs: dict | None = None) -> Iterator[E.BaseEvent]:
    """Kick off a Flow whose ``@human_feedback`` provider raises ``HumanFeedbackPending``.

    If the flow pauses, the run ends with an AG-UI interrupt whose id is the
    paused ``flow_id``; its metadata carries what the person must approve and
    the labels the decision may take."""
    from crewai.flow import HumanFeedbackPending

    tr = AguiTranslator(thread_id, run_id)
    yield from tr.start()
    result = flow.kickoff(inputs=inputs or {})
    if isinstance(result, HumanFeedbackPending):
        ctx = result.context
        yield from tr.interrupt(
            ctx.flow_id,
            ctx.message,
            metadata={"proposal": ctx.method_output, "choices": list(ctx.emit or []), "method": ctx.method_name},
        )
        return
    yield from tr.finish(str(result))


def resume_flow(flow_cls: Any, persistence: Any, resume_entry: dict, *, thread_id: str, run_id: str) -> Iterator[E.BaseEvent]:
    """Apply one AG-UI ``resume`` entry to a paused flow.

    ``status: "resolved"`` with ``payload: {"decision": "<emit label>"}`` resumes
    with that exact label. Exact labels are matched without an LLM; free text is
    sent to the decorator's ``llm`` and fails without a provider key.
    ``status: "cancelled"`` (or no decision) resumes with "", which takes
    ``default_outcome``: make that the safe outcome."""
    tr = AguiTranslator(thread_id, run_id)
    yield from tr.start()
    decision = ""
    if resume_entry.get("status") == "resolved":
        decision = str((resume_entry.get("payload") or {}).get("decision") or "")
    result = flow_cls.from_pending(resume_entry["interrupt_id"], persistence).resume(decision)
    yield from tr.finish(str(result))
