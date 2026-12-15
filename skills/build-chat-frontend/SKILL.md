---
name: build-chat-frontend
description: "Putting a chat UI in front of a CrewAI conversational Flow or Agent with the AG-UI protocol: translating Flow.stream_turn() frames (llm_stream_chunk, tool_usage_started/finished, agent execution, conversation_turn_*) into AG-UI events over SSE, a FastAPI /agent endpoint taking RunAgentInput, human approval as an AG-UI interrupt (RUN_FINISHED outcome interrupt, resume entries) backed by @human_feedback and HumanFeedbackPending, and a backend gateway that drives a flow deployed on CrewAI AMP through /chat/start, /chat/{id}/message and the /chat/{id}/stream/events SSE stream. Use when building a React or other web chat for a crew or flow, wiring AG-UI or CopilotKit to CrewAI, streaming tokens and tool calls to a browser, adding an approve/reject card, calling a deployed conversational flow from your own app, or when tokens never stream, the answer shows twice, an approval hangs, tool spans are hours off, or a resume run returns 409."
---

# Build a Chat Frontend for CrewAI (AG-UI)

How to stream a CrewAI conversation to a web UI with [AG-UI](https://docs.ag-ui.com), take a person's approval in the middle of a run, and switch the same UI between a local flow and a flow deployed on CrewAI AMP.

Verified against crewai 1.15.52 and ag-ui-protocol 1.0.0 on 2026-12-15 with an offline stub LLM (`references/test_agui_bridge.py`, `references/test_server_example.py`: 9 tests, no network).
The AMP chat API rows in [references/amp-chat-gateway.md](references/amp-chat-gateway.md) were observed on a live deployment running crewai 1.15.50. Re-check them on yours.
Run `crewai version` first. If the major or minor version differs, re-check the version-sensitive rows with the `ask-docs` skill.

---

## 1. Shape of the system

```
browser (AG-UI client)  --POST /agent, SSE-->  your backend  --in-process-->  Flow.stream_turn()
                                                     |
                                                     +--HTTPS + bearer token-->  AMP /chat/* (deployed flow)
```

- The browser speaks AG-UI only. It never holds an AMP token and never calls AMP.
- The backend owns sessions, approvals, identity and the switch between local and AMP (an env flag such as `CHAT_BACKEND=local|amp`).
- The UI can be replaced. The same `/agent` endpoint serves a React app, CopilotKit or any other AG-UI client.

Build the flow first: `crewai create flow <name>`, then make it conversational (the **build-flow** skill, section 10). For a single agent with tools, `Agent(conversational=True)` plus `agent.as_flow().stream_turn(...)` gives you the same frames (the **build-conversational-agent** skill).

---

## 2. Frames to AG-UI events

`Flow.stream_turn(message, session_id=...)` yields `StreamFrame`s (`type`, `channel`, `data`, `timestamp`). [references/agui_bridge.py](references/agui_bridge.py) maps them to AG-UI events:

| Frame `type` | AG-UI events |
|---|---|
| `llm_stream_chunk` (`data.chunk`), or AMP `token` (`data.content`) | `TEXT_MESSAGE_START` once, then `TEXT_MESSAGE_CONTENT` per chunk |
| `tool_usage_started` | `TOOL_CALL_START`, `TOOL_CALL_ARGS`, `TOOL_CALL_END` |
| `tool_usage_finished` | `TOOL_CALL_RESULT`, with the same `tool_call_id` as its start |
| `agent_execution_started` / `lite_agent_execution_started` (and `_completed`) | `STEP_STARTED` / `STEP_FINISHED` named by agent role |
| `conversation_route_selected` | `CUSTOM` `route_selected` |
| anything else | nothing (see the reference to surface it while developing) |

Every run starts with `RUN_STARTED` and ends with exactly one of `RUN_FINISHED`, `RUN_FINISHED` with an interrupt outcome (section 4) or `RUN_ERROR`.

```python
from agui_bridge import stream_conversational_turn

for event in stream_conversational_turn(flow, "Where is order A-17?", thread_id=thread_id, run_id=run_id):
    yield encoder.encode(event)          # ag_ui.encoder.EventEncoder -> "data: {...}\n\n"
```

Rules (each one is covered by a test):
- **Correlate tool results by `(agent_role, tool_name)` in FIFO order.** Frames carry no shared call id. `tool_args` is a JSON string on `tool_usage_started` and a dict on `tool_usage_finished`.
- **Send the final reply only when nothing streamed.** With the fallback in place, a provider that does not stream (or an AMP stream that delivered no tokens) still shows the answer, and a provider that streamed is not shown twice.
- **Skip chunks that carry `data.tool_call`.** They are tool-argument streaming, not answer text.
- **In a multi-agent flow, stream one agent.** Every agent's tokens arrive as chunks. Pass `answer_agent="<role>"` so the chat shows only the agent that writes the user-facing answer, and show the others' work as steps.
- **One flow instance per thread, one turn at a time.** Refuse a second message for a busy thread with 409. Never share a conversational flow between users.
- **Never leave the stream open on an exception.** Convert it to `RUN_ERROR`.

---

## 3. The endpoint

[references/server_example.py](references/server_example.py) is a tested FastAPI endpoint:

- `POST /agent` takes AG-UI `RunAgentInput`. Clients send **camelCase** JSON (`threadId`, `runId`, `forwardedProps`, `interruptId`). Parse with `RunAgentInput.model_validate(body)`, and `entry.model_dump()` gives you snake_case.
- crewai turns are synchronous. Iterate the generator in a worker thread (`asyncio.to_thread(next, it, sentinel)`) so one slow turn does not block other clients.
- Answer with `StreamingResponse(..., media_type=EventEncoder(accept=...).get_content_type())`.
- In development, have Vite proxy `/agent` to the Python server. In production, build the UI and serve `dist/` from the same server on one port.

The browser side is about 40 lines without a dependency: POST the `RunAgentInput`, read `res.body` with a `TextDecoder`, split on blank lines, `JSON.parse` each `data:` line and switch on `event.type`. You can use `@ag-ui/client` instead.

---

## 4. Human approval as an interrupt

Never block a worker thread waiting for a person. The run that needs approval **ends**. The decision starts a **new run**.

```python
# Flow side: stage, don't write. The write happens only on the "approved" route.
class Pause:
    def request_feedback(self, context, flow):
        raise HumanFeedbackPending(context=context)

class OrderFlow(Flow):
    @start()
    @human_feedback(message="Place this order?", emit=["rejected", "approved"],
                    llm="openai/gpt-4o-mini", default_outcome="rejected", provider=Pause())
    def stage(self):
        return {"sku": "X-1", "qty": 2}          # shown on the approval card

    @listen("approved")
    def write(self, result): ...               # the only place that writes
```

1. `run_flow_until_decision(flow, ...)` kicks off. If the flow returns `HumanFeedbackPending`, the run ends with `RUN_FINISHED` and `outcome = {"type": "interrupt", "interrupts": [{id: <flow_id>, reason: "human_approval", message, metadata: {proposal, choices}}]}`.
2. The client shows the card, disables the chat input, and sends a new run with `resume: [{"interruptId": id, "status": "resolved", "payload": {"decision": "approved"}}]`, or `status: "cancelled"`.
3. `resume_flow(OrderFlow, persistence, entry, ...)` calls `OrderFlow.from_pending(id, persistence).resume(decision)`.

| Rule | Why (verified on 1.15.52) |
|---|---|
| Send the **exact** `emit` label from the button (`approved`, not `Approved` or "yes please") | An exact label (after `strip()`, case-sensitive) is matched without an LLM. Anything else goes to the decorator's `llm`, and with no provider key it raises `HumanFeedbackCollapseError` |
| Make `default_outcome` the safe outcome and map `cancelled` to `""` | Empty feedback takes `default_outcome`, so cancel, timeout and a stray empty submit can never approve |
| Track open interrupt ids. Answer an unknown or already-answered id with **409** | A double click or a replayed request cannot write twice (tested) |
| Expire open interrupts (for example after 300 s) and reject a pending one when the user asks something new | A run nobody answers otherwise stays paused, on AMP too |
| Check the approver's role separately from the requester's | Requesting and approving are different permissions |
| Give `llm=` a model string, not a `BaseLLM` instance | The paused context rebuilds the LLM from a string on resume (**build-flow** skill) |

`Interrupt` also has `expires_at` and `response_schema`. Set `expires_at` so the client can show a countdown.

---

## 5. Switching to a deployed flow

Keep the AG-UI side unchanged and swap the source of frames. AMP's chat stream sends frames with the same `type`/`data`/`timestamp` fields, so `AguiTranslator.frame()` handles them as dicts. The full gateway (endpoints, frame list, pause and resume, session end, and the observed quirks) is in [references/amp-chat-gateway.md](references/amp-chat-gateway.md). The rules that matter most:

- One turn per AMP session at a time. Stop reading at `turn_completed`, `turn_failed` or `turn_paused`.
- If no `token` frame arrived, take the reply from `/chat/{id}/history` after `/status` is terminal, and strip any prefix you already sent.
- AMP timestamps without a zone are UTC (`parse_utc`).
- End sessions when the user leaves, on idle and on shutdown. Reject any paused turn first.
- Set `trace_scope="turn"` on `ConversationConfig` so each message is its own trace in AMP. Otherwise one long session is one trace.
- Deploying is an organization change: get the owner's go-ahead (the **deploy-to-amp** skill).

---

## 6. Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| The answer appears twice | Final reply sent after the same text streamed | Send the reply only when `streamed_text` is empty (`finish()`) |
| No answer appears; tools and steps do | The provider or AMP did not stream tokens, and nothing sends the final text | Fall back to `session.result` (local) or `/history` (AMP) |
| Chat shows a researcher's draft before the real answer | Every agent's tokens are forwarded | `answer_agent="<writer role>"`; show other agents as steps |
| Tool result attached to the wrong call | Matched by tool name only | Key by `(agent_role, tool_name)`, FIFO |
| `422` from your endpoint on a valid client request | Parsing the body with snake_case field names | `RunAgentInput.model_validate(await request.json())` |
| Other users' requests stall while one turn runs | A synchronous turn runs on the event loop | Iterate in `asyncio.to_thread` |
| `HumanFeedbackCollapseError` on approve | The button sends free text or a differently cased label | Send the exact `emit` label |
| Approve writes twice | Resume accepted for an interrupt already answered | Track open ids; 409 on unknown or answered |
| Approval card hangs forever | No expiry; or the user asked a new question and the old interrupt was never rejected | Expire and auto-reject |
| Tool timings in the UI are hours off (AMP) | Zone-less timestamps read as local time | Treat them as UTC |
| `RuntimeError` / interleaved replies when two tabs share a thread | Two turns on one session | One lock per thread; 409 on the second |
| `stream_turn` raises `ValueError: ... only available on conversational flows` | Flow is not conversational | Decorate with `@ConversationConfig(...)` (**build-flow** section 10) |

---

## 7. Checklist

- [ ] Flow scaffolded with `crewai create flow`, made conversational, `trace_scope="turn"`
- [ ] Backend translates frames with tool-result correlation, one-agent text streaming and the final-reply fallback
- [ ] `/agent` parses camelCase `RunAgentInput`, streams SSE from a worker thread, and converts exceptions to `RUN_ERROR`
- [ ] One flow instance and one lock per thread; 409 on a busy thread
- [ ] Writes happen only on the approved route; the button sends the exact `emit` label; `default_outcome` is the safe one
- [ ] Open interrupts tracked, expired and auto-rejected; 409 on unknown or answered ids; approver role checked
- [ ] AMP token, if any, lives only in the backend environment; sessions are ended; paused turns rejected before ending
- [ ] Offline tests with the stub LLM cover a turn, streaming, approve, cancel and a replayed resume

---

## References

- [agui_bridge.py](references/agui_bridge.py): the frame translator and local runners (copy into your backend)
- [server_example.py](references/server_example.py): a FastAPI `/agent` endpoint
- [test_agui_bridge.py](references/test_agui_bridge.py), [test_server_example.py](references/test_server_example.py): offline tests (needs `stub_llm.py` from **test-crewai-project**)
- [amp-chat-gateway.md](references/amp-chat-gateway.md): driving a deployed conversational flow, with observed quirks
- [source-receipts.md](references/source-receipts.md): the source behind each verified claim

Related skills:

- **build-flow**: conversational flows, `@human_feedback`, `from_pending().resume()`
- **build-conversational-agent**: a single conversational `Agent`, `tools_requiring_approval`, serving sessions
- **govern-agent-actions**: what to check before a write is staged, and how to prove it
- **deploy-to-amp**, **call-deployed-crew**: getting the flow onto AMP and calling it
- **test-crewai-project**: the stub LLM these tests use
