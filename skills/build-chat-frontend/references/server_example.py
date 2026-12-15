"""Minimal FastAPI AG-UI endpoint over agui_bridge.py.

    pip install fastapi uvicorn ag-ui-protocol
    uvicorn server_example:app --port 8000

POST /agent takes an AG-UI RunAgentInput (camelCase JSON, as every AG-UI
client sends it) and streams AG-UI events as SSE. A body with `resume` answers
an open interrupt instead of asking a new question.

Replace `make_flow`, `ApprovalFlow` and `PERSISTENCE` with your own. Keep one
conversational flow instance per thread, and one turn per thread at a time.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from typing import Any

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from agui_bridge import resume_flow, run_flow_until_decision, stream_conversational_turn

app = FastAPI()

# Wire these to your project (the tests replace them).
make_flow: Callable[[], Any] = lambda: None  # noqa: E731  conversational Flow factory
ApprovalFlow: Any = None  # Flow class whose @human_feedback provider raises HumanFeedbackPending
PERSISTENCE: Any = None  # e.g. SQLiteFlowPersistence("/var/lib/app/flows.db")

_flows: dict[str, Any] = {}
_locks: dict[str, threading.Lock] = {}
_open_interrupts: set[str] = set()


def _sse(events: Iterator[Any], accept: str | None) -> StreamingResponse:
    encoder = EventEncoder(accept=accept)

    async def body():
        # crewai turns are synchronous: run the generator in a worker thread so
        # the event loop keeps serving other clients.
        it = iter(events)
        sentinel = object()
        while (event := await asyncio.to_thread(next, it, sentinel)) is not sentinel:
            yield encoder.encode(event)

    return StreamingResponse(body(), media_type=encoder.get_content_type())


@app.post("/agent")
async def agent(request: Request) -> StreamingResponse:
    run = RunAgentInput.model_validate(await request.json())
    accept = request.headers.get("accept")

    if run.resume:
        entry = run.resume[0].model_dump()  # snake_case: interrupt_id, status, payload
        if entry["interrupt_id"] not in _open_interrupts:
            raise HTTPException(409, "That approval is no longer pending.")
        _open_interrupts.discard(entry["interrupt_id"])
        return _sse(resume_flow(ApprovalFlow, PERSISTENCE, entry, thread_id=run.thread_id, run_id=run.run_id), accept)

    text = next((m.content for m in reversed(run.messages) if m.role == "user"), "")
    if not text:
        raise HTTPException(422, "No user message.")

    if (run.forwarded_props or {}).get("mode") == "approval":
        def staged() -> Iterator[Any]:
            for event in run_flow_until_decision(ApprovalFlow(persistence=PERSISTENCE), thread_id=run.thread_id, run_id=run.run_id):
                outcome = getattr(event, "outcome", None)
                if outcome is not None and outcome.type == "interrupt":
                    _open_interrupts.update(i.id for i in outcome.interrupts)
                yield event
        return _sse(staged(), accept)

    lock = _locks.setdefault(run.thread_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "A turn is already running for this thread.")
    flow = _flows.setdefault(run.thread_id, make_flow())

    def turn() -> Iterator[Any]:
        try:
            yield from stream_conversational_turn(flow, text, thread_id=run.thread_id, run_id=run.run_id)
        finally:
            lock.release()

    return _sse(turn(), accept)
