# Source receipts

The installed crewai 1.15.50 source behind each claim in the skill. Paths are relative to `site-packages/`. Line numbers drift between releases, so search for the quoted string or symbol rather than trusting the number. Every behavior row was also run against 1.15.50 with the stub LLM from the `test-crewai-project` skill.

Re-check after an upgrade:

```bash
uv run python -c "import inspect, crewai.agent.conversation as m; print(inspect.getsourcefile(m))"
```

---

## Agent surface

| Claim | Source |
|---|---|
| `conversational` field, default `False` | `crewai/agent/core.py:320` |
| `state`, `agent_hidden_state`, `agent_readonly_state`, `external_editable_state`, `tools_requiring_approval` fields | `crewai/agent/core.py:324-359` |
| `as_flow()` raises `Agent conversations require conversational=True`; builds the flow once per Agent | `crewai/agent/core.py:2050-2070` |
| `as_flow()` passes `approvals=bool(self.tools_requiring_approval)` | `crewai/agent/core.py:2068` |
| `handle_turn()` forwards kwargs to `Flow.handle_turn`; hides console output unless `verbose` | `crewai/agent/core.py:2072-2084` |
| `chat(tui=...)` forwards to `Flow.chat` | `crewai/agent/core.py:2086-2099` |
| No `stream_turn` on `Agent` | not defined in `crewai/agent/core.py`; `Flow.stream_turn` in `crewai/flow/conversational_mixin.py:540` |
| Copies drop the session (`__copy__`, `__deepcopy__`) | `crewai/agent/core.py:2041-2048` |
| State list validation messages | `crewai/agent/core.py:594, 601, 609` |

## Session bridge (`crewai/agent/conversation.py`)

| Claim | Source |
|---|---|
| Overlapping turn: `An Agent conversation turn is already running` | `:390` |
| Other session id: `An Agent conversation belongs to one session` | `:397` |
| New message while an approval waits: `This conversation is waiting for a tool call's approval` | `:408` |
| `@persist` applied only with `state` or approvals, so a stateless agent saves nothing | `:561-562` |
| Saves only after `converse_turn` / `continue_turn` | `_persist_method_completion`, `:417-422` |
| State tools offered only when a field is mutable | `_AgentTurnState.tools`, `:250-251` |
| `Not updated: ...` messages for read-only, hidden, invalid JSON, validation errors | `:296, 299, 317, 321, 332` |
| Data message placed before the newest user message, never stored | `_with_data_message`, `:175` |
| Read-only vs editable state instructions | `:157-158` |
| Approval pause provider, not a review queue | `_ChatConfirmation`, `:73-86` |

## Flow side

| Claim | Source |
|---|---|
| `Flow.handle_turn(message, *, session_id, intents, intent_llm, state, **kickoff_kwargs)`; returns `HumanFeedbackPending` unchanged | `crewai/flow/conversational_mixin.py:444, 512` |
| Caller `state=` filtered to `external_editable_state` | `_editable_external_state`, `crewai/flow/conversational_mixin.py:653` |
| `chat()` options; TUI rejects REPL-only options; needs an interactive terminal | `crewai/flow/conversational_mixin.py:691, 727, 739` |
| `output_fn` receives `assistant_prefix` + reply | `crewai/flow/conversational_mixin.py:799` |
| `install_persistence()` makes later saves use the instance store | `crewai/flow/runtime/__init__.py:906-909, 3150-3157` |
| `resume()` on a flow with no in-memory pending context: `No pending feedback context. Use from_pending()` | `crewai/flow/runtime/__init__.py:1430` |
| `from_pending(flow_id, persistence=None)` | `crewai/flow/runtime/__init__.py:1270` |
| Default store: `flow_states.db` under `db_storage_path()`, named after the cwd | `crewai/flow/persistence/sqlite.py:75-77`; `crewai_core/paths.py:18-28` |

## Tools

| Claim | Source |
|---|---|
| `current_state()` and its `RuntimeError` | `crewai/tools/agent_state.py:68-84` |
| A listed tool outside a conversation turn: `needs a person's approval, which this run can't ask for` | `crewai/tools/agent_state.py:96` |
| `keep_across_turns` default `True` | `crewai/tools/base_tool.py:215` |
| Tool messages kept for the 10 most recent replies | `_KEPT_TOOL_REPLIES = 10`, `crewai/flow/conversational.py:227` |

## Projects and CLI

| Claim | Source |
|---|---|
| `load_agent_project(path)` | `crewai/project/agent_project.py:25` |
| `crewai create agent --format [python\|json\|yaml]`, JSON default | `crewai create --help` (crewai_cli 1.15.50) |
| Tool picker only when interactive and not Python | `crewai_cli/create_agent.py:30` |

## Version gates (crewAI git tags)

| Feature | Commit | First tag |
|---|---|---|
| Conversational Agent sessions | `305d6a0e8` | 1.15.36 |
| `crewai create agent`, `load_agent_project` | `069bbb255` | 1.15.37 |
| Typed state | `797ca4ed4` | 1.15.46 |
| `install_persistence` | `77237aeca` | 1.15.46 |
| Tool approval | `7e0a6e89a` | 1.15.48 |
| Tool calls kept across turns | `c3c60bf18` | 1.15.48 |
| State tools only when a field is mutable | `61a0d1efe` | 1.15.49 |
| Save state once per turn | `e35890dd0` | 1.15.50 |

## Added after building the IT helpdesk example (crewai 1.15.51)

Line numbers are from 1.15.51. On 1.15.51 the evaluator re-checked the `conversation.py` rows above (lines 390, 397, 408, 561), and they had not moved.

| Claim | Source | Run |
|---|---|---|
| Only the exact `"approve"` approves (whitespace stripped, case-sensitive) | `crewai/agent/conversation.py:553` | `"Approve"` and `"ok"` declined the call |
| `update_state` drops `None` values, so it cannot clear a field | `crewai/agent/conversation.py:287` | Offline test and a live run: the field stayed set |
| Withheld tool results become `[Result withheld: ...]`; replies are not touched | `crewai/flow/conversational.py:228` | Live transcript: the stored result was the placeholder, and the reply still quoted the key |
| `load_pending_feedback(flow_uuid)` returns `(state, PendingFeedbackContext)` or `None` | `crewai/flow/persistence/sqlite.py:439` | Restart test |
| `from_pending()` with nothing waiting: `No pending feedback found for flow_id` | `crewai/flow/runtime/__init__.py:1320` | Test |
| Console suppression switch | `crewai_core/printer.py:18` | An answer printed 0 panels inside `copy_context()` with the switch on |
| Concurrent `resume("approve")` runs the tool twice without an external lock | no guard on the `from_pending`/`resume` path; the turn lock (`crewai/agent/conversation.py:390`) only wraps `handle_turn` | Two threads filed two tickets; with a per-session lock, one |
