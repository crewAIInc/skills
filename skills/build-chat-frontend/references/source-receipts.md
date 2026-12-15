# Source receipts

The source behind each verified claim in the skill, from the installed crewai **1.15.52** and ag-ui-protocol **1.0.0**. Paths are relative to `site-packages/`. Line numbers drift between releases, so search for the symbol after an upgrade.

Rows marked **AMP** were observed on a live deployment running crewai 1.15.50 in December 2026. The open-source package does not contain them, so re-check them on your deployment.

## crewai

| Claim | Source |
|---|---|
| `Flow.stream_turn(message, *, session_id, ..., stream=True, state=None)` yields frames, then `.result` | `crewai/flow/conversational_mixin.py:642` |
| Frames are `StreamFrame(id, seq, type, channel, namespace, timestamp, data)` | `crewai/types/streaming.py:31` |
| Token text arrives as `llm_stream_chunk` with `data.chunk` | `crewai/events/types/llm_events.py:187` |
| Turn lifecycle: `conversation_turn_started` / `_completed` / `_failed` | `crewai/events/types/flow_events.py:205-224` |
| `human_feedback_requested` carries `method_name`, `output`, `message`, `emit`, `request_id` | `crewai/events/types/flow_events.py:244-265` |
| `trace_scope` is `"turn"`, `"session"` or `None` | `crewai/flow/conversation.py:49`, `crewai/flow/conversational.py:108-115` |
| `tool_usage_started.data.tool_args` is a JSON string; `tool_usage_finished.data.tool_args` is a dict | observed in `test_agui_bridge.py` frames on 1.15.52 |
| `Flow.from_pending(flow_id, persistence)` then `.resume(feedback)` | `crewai/flow/runtime/__init__.py:1285, 1374` |
| Resume feedback that exactly equals an `emit` label (after `strip()`, case-sensitive) skips the LLM | `crewai/flow/runtime/__init__.py:3816` (inside `_finalize_human_feedback`, 3798) |
| Empty feedback takes `default_outcome`, else `emit[0]` | same function, the lines above 3816 |
| Free-text feedback with no provider key raises `HumanFeedbackCollapseError` | reproduced on 1.15.52 with `OPENAI_API_KEY` unset |

## ag-ui-protocol

| Claim | Source |
|---|---|
| `RunFinishedEvent.outcome` is `success`, `interrupt` (with `interrupts`) or `cancelled` | `ag_ui/_generated/models.py` (`RunFinishedInterruptOutcome`) |
| `Interrupt` fields: `id`, `reason`, `message`, `tool_call_id`, `response_schema`, `expires_at`, `metadata`, `subagent_run_id` | `ag_ui/_generated/models.py:1663` |
| `RunAgentInput.resume` is a list of `ResumeEntry(interrupt_id, status, payload, metadata)`; `status` is `resolved` or `cancelled` | `ag_ui/_generated/models.py:1528` |
| The wire format is camelCase (`threadId`, `interruptId`); `model_validate` accepts it, `model_dump()` gives snake_case | `test_server_example.py` |
| `EventEncoder().encode(event)` gives `data: {...}\n\n`; content type `text/event-stream` | `ag_ui/encoder` and `test_agui_bridge.py::test_every_event_encodes_as_sse` |

## AMP (observed, not in the package)

| Claim | Where it was seen |
|---|---|
| `/chat/start`, `/chat/{id}/message`, `/chat/{id}/stream/events`, `/chat/{id}/history`, `/inspect` | live deployment; also listed in the deploy-to-amp skill's `references/agent-projects.md` |
| Frame types `token`, `turn_started`, `turn_completed`, `turn_failed`, `turn_paused` | live deployment |
| Tokens may arrive all at once or not at all; history can lag the final frame | live deployment, repeated across sessions |
| Naive (zone-less) timestamps are UTC | live deployment; tool spans were off by the UTC offset when read as local time |
| A paused turn was resumed with `POST /resume_feedback {"flow_id", "feedback"}` | live deployment. Not on the public API reference |
