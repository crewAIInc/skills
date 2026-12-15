# Source receipts

The installed crewai **1.15.52** source behind each crewai claim in the skill. Paths are relative to `site-packages/`. Line numbers drift between releases, so search for the symbol after an upgrade.

| Claim | Source |
|---|---|
| `register_before_tool_call_hook` / `register_after_tool_call_hook` | `crewai/hooks/tool_hooks.py:208, 245` |
| A hook returning `False` blocks the tool; `None` allows it | `crewai/hooks/tool_hooks.py` (docstring and dispatch, around 145-160, 220-240) |
| The model receives `Tool execution blocked by hook. Tool: <name>` | `crewai/agents/agent_executor.py:2375`, `crewai/utilities/agent_utils.py:1701`, `crewai/utilities/tool_utils.py:125, 289`; reproduced in `test_guardrails.py::test_hook_refuses_write_tool_for_viewer` |
| `ToolCallHookContext` fields: `tool_name`, `tool_input` (mutable), `tool`, `agent`, `task`, `crew`, `tool_result` (after hooks) | `crewai/hooks/tool_hooks.py:31` |
| Decorator form with `tools=` and `agents=` filters | `crewai/hooks/decorators.py:192` (`before_tool_call`), `after_tool_call` below it |
| `clear_all_global_hooks()` | `crewai/hooks/__init__.py:47` |
| `@human_feedback` exact-label resume skips the LLM; empty feedback takes `default_outcome` | `crewai/flow/runtime/__init__.py:3798-3816`; see the build-chat-frontend skill's receipts |
| Routing in `route_turn` runs before any listener builds an agent (zero LLM calls on a block) | `test_guardrails.py::test_blocked_request_spends_no_tokens_and_is_audited` |

`SafetyGate`, `verify_grounding` and `check_register` are plain Python and depend on no crewai internals.
