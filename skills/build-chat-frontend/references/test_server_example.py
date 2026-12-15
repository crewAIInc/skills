"""HTTP-level tests for server_example.py: the camelCase AG-UI wire format,
SSE framing, an approval interrupt answered by a resume run, and 409s.

    pip install "crewai==1.15.52" ag-ui-protocol fastapi httpx pytest
    pytest -q test_server_example.py
"""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

import server_example
import test_agui_bridge as fx  # reuses the flows and stub LLM from the bridge tests
from crewai.flow.persistence import SQLiteFlowPersistence
from stub_llm import StubLLM


def body(text=None, *, thread="th-1", resume=None, mode=None):
    b = {
        "threadId": thread,
        "runId": str(uuid.uuid4()),
        "state": {},
        "messages": [] if text is None else [{"id": "m1", "role": "user", "content": text}],
        "tools": [],
        "context": [],
        "forwardedProps": {"mode": mode} if mode else {},
    }
    if resume:
        b["resume"] = [resume]
    return b


def events(resp):
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


@pytest.fixture()
def client(tmp_path):
    server_example._flows.clear()
    server_example._open_interrupts.clear()
    server_example.make_flow = lambda: fx.make_support_flow(StubLLM(responses=["Order A-17 has shipped."]))
    server_example.ApprovalFlow = fx.OrderFlow
    server_example.PERSISTENCE = SQLiteFlowPersistence(str(tmp_path / "flows.db"))
    return TestClient(server_example.app)


def test_chat_turn_over_http_is_camel_case(client):
    evs = events(client.post("/agent", json=body("Where is order A-17?")))
    assert evs[0]["type"] == "RUN_STARTED" and evs[0]["threadId"] == "th-1"
    assert evs[-1]["type"] == "RUN_FINISHED"
    assert "".join(e["delta"] for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT") == "Order A-17 has shipped."


def test_interrupt_then_resume_over_http(client):
    fx.WRITES.clear()
    evs = events(client.post("/agent", json=body("stage an order", mode="approval")))
    outcome = evs[-1]["outcome"]
    assert outcome["type"] == "interrupt"
    intr = outcome["interrupts"][0]
    assert fx.WRITES == []
    resume = {"interruptId": intr["id"], "status": "resolved", "payload": {"decision": "approved"}}
    done = events(client.post("/agent", json=body(resume=resume)))
    assert "Order placed." in "".join(e["delta"] for e in done if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert len(fx.WRITES) == 1
    # answering the same interrupt twice is refused, so a double click cannot write twice
    assert client.post("/agent", json=body(resume=resume)).status_code == 409


def test_unknown_interrupt_is_409(client):
    resume = {"interruptId": "nope", "status": "resolved", "payload": {"decision": "approved"}}
    assert client.post("/agent", json=body(resume=resume)).status_code == 409
