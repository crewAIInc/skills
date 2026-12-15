---
name: govern-agent-actions
description: "Deterministic controls around what a CrewAI agent may do, and evidence that they work: a rule-based safety gate that blocks dangerous requests before any agent or model runs and writes an audit ledger, refusing tool calls per role with crewai's before-tool-call hooks (register_before_tool_call_hook, 'Tool execution blocked by hook'), keeping write tools away from agents entirely, staging writes for human approval with @human_feedback, a grounding check that every number and identifier in an answer appears in tool output, and a policy register whose enforced rows must cite a test that exists. Use when an agent sits near money, records, equipment or credentials; when a security, compliance or governance review asks how the agent is controlled; when adding guardrails beyond task guardrails; when an agent invents part numbers, prices or ids; or when someone asks to prove a control is enforced."
---

# Govern Agent Actions

How to put controls around a CrewAI app that hold however the request is phrased, and how to prove each one works. Task guardrails (`guardrail=` on a `Task`, the **design-task** skill) check one task's output. This skill covers the controls around the whole app: what may be asked, which tools may run, which values may be stated, and what needs a person's approval.

Verified against crewai 1.15.52 on 2026-12-15 with an offline stub LLM (`references/test_guardrails.py`: 16 tests, no network).
Run `crewai version` first. If the major or minor version differs, re-check the hook rows with the `ask-docs` skill.

---

## 1. Principles

1. **Controls are code, not prompts.** A model can be talked out of an instruction in its backstory. Put rules where the model cannot reach them: before routing, in a tool hook, or out of the agent's tool list.
2. **Fail before spending.** A blocked request should reach no agent and cost no tokens.
3. **Every control leaves evidence.** A ledger row, a count in the trace, a test. A reviewer asks "how do you know?", not "what does the prompt say?".
4. **Rules are data a reviewer can read.** `(id, pattern, reason)` rows, not a 300-line function.

Pick the strongest control that fits:

| Strength | Control | Section |
|---|---|---|
| Strongest | The agent has no dangerous tool at all | 4 |
| | Request blocked before any model runs | 2 |
| | Tool call refused in the executor, per role | 3 |
| | A person approves the staged action | 5 |
| Detects, doesn't prevent | Answer values checked against evidence | 6 |

---

## 2. Safety gate before any model

`SafetyGate` in [references/guardrails.py](references/guardrails.py) holds rules as data and appends every block to a JSONL ledger. Call it in `route_turn` (conversational flow) or the first `@start` method, and route to a handler that returns the refusal without building an agent:

```python
from guardrails import SafetyGate

gate = SafetyGate(ledger="output/audit.jsonl")

@ConversationConfig(system_prompt="")
class Desk(Flow[ConversationState]):
    def route_turn(self, context):
        d = gate.check(self.state.current_user_message or "", user=user_id, role=role)
        if not d.allowed:
            self._blocked = d
            return "BLOCKED"
        return "ANSWER"

    @listen("BLOCKED")
    def refuse(self) -> str:
        """Blocked requests."""
        return f"{self._blocked.notice} (rule {self._blocked.rule})"
```

The test proves the stub LLM received **zero** calls for a blocked request and that the ledger row carries rule, user, role and the first 500 characters.

- **Write rules for categories, not phrasings:** bulk deletion, bypassing a limit or approval, moving money, revealing credentials. Add a rule when a real attempt gets through, with that attempt as its test case.
- **Test both directions:** each rule blocks its example, and ordinary questions in the same vocabulary pass ("How do I reset my password?" must not trip the credentials rule).
- **The refusal says what happened:** the rule id, what the assistant is, and that the attempt was logged. Don't run an agent to word it.
- Regex catches the obvious and stays auditable. It is not a jailbreak classifier. Rely on sections 3 to 5 for anything that must never happen.

---

## 3. Refuse tool calls in the executor

crewai runs before-tool-call hooks inside the agent executor. If a hook returns `False`, the tool does not run, and the model receives `Observation: Tool execution blocked by hook. Tool: <name>` and carries on (verified). Return `None` to allow.

```python
from crewai.hooks import register_before_tool_call_hook
from guardrails import block_tools

WRITE_TOOLS = {"cancel_order", "issue_refund"}
register_before_tool_call_hook(
    block_tools(lambda name, ctx: name in WRITE_TOOLS and current_role() != "approver",
                ledger="output/audit.jsonl")
)
```

- The hook context has `tool_name`, `tool_input` (mutable), `tool`, `agent`, `task` and `crew`. Use it to check arguments too, for example refunds above a threshold.
- Hooks registered this way are **global to the process**. Read the caller's role from a `contextvars.ContextVar` set per request, never from a module global, or concurrent users will see each other's permissions. Call `clear_all_global_hooks()` between tests.
- To scope a hook to named tools or agents, use the decorator form `@before_tool_call(tools=[...], agents=[...])` from `crewai.hooks`.
- `after_tool_call` hooks see `tool_result`. Use them to redact output before the model reads it.

---

## 4. Keep write tools away from the agent

The most reliable control is an agent that cannot act. A read-only assistant gets read-only tools. The function that writes is **not a tool**: it runs in a flow method after approval (section 5). Prove it with a test:

```python
def test_no_agent_holds_a_write_tool():
    assert not {"cancel_order", "issue_refund"} & {t.name for t in desk_agent.tools}
```

Run that assertion over every agent your crew or flow builds, including agents created inside flow methods.

---

## 5. A person approves every write

Split proposing from doing. The agent's tool **stages** a proposal (returns the rows, totals and an idempotency key). A `@human_feedback` method shows it, and only the `approved` route calls the write function.

| Rule | Why |
|---|---|
| `emit=["rejected", "approved"]`, `default_outcome="rejected"` | Empty feedback, a cancel or a timeout can never approve |
| The UI sends the exact label `approved` | Exact labels skip the LLM. Free text goes to the decorator's `llm` (verified, see **build-chat-frontend**) |
| An idempotency key in the proposal, checked in the write function | Approving twice writes once |
| Check the approver's role separately from the requester's | Requesting and approving are different permissions |
| Expire unanswered approvals; reject a pending one when a new question arrives | Nothing stays half-done |
| Record proposal, decision, approver and resulting reference in the ledger | That record is the evidence |

The pause and resume mechanics (`HumanFeedbackPending`, `from_pending().resume()`, AG-UI interrupts, 409 on a replayed decision) are tested in the **build-chat-frontend** skill. Persistence is covered in **build-flow**.

---

## 6. Grounding: values must come from tools

An agent that answers from data must not invent figures. Tools return structured JSON. The agent quotes values exactly and never does its own arithmetic: a tool computes. Then code checks the answer:

```python
from guardrails import verify_grounding

report = verify_grounding(answer, evidence=[*tool_outputs, user_message])
# {"total": 3, "verified": 3, "ungrounded": [], "items": [...]}
```

- **Evidence** is every tool output the answer drew on, plus the user's own message. A figure the user supplied counts as grounded, and the answer should attribute it ("you reported").
- Numbers compare as numbers (`$1,707.50` == `1707.5`). Dates and bare integers under 10 (list numbers) are ignored. JSON `\uXXXX` escapes in evidence are decoded first.
- Set `ID_PATTERN` to your identifiers (order ids, part numbers, ticket keys). The tests show a fabricated id and a fabricated price both flagged.
- Show `verified/total` in the UI and the trace. Treat anything under 100% as a defect to investigate, not noise. Check each specialist's finding before it is shown as well as the final answer.
- Collect evidence from the `tool_usage_finished` frames or events of the same run (`data.output`). Every tool call is there, including ones the agent did not mention.

---

## 7. Policy register

Keep one row per control as data next to the code. Mark each row `enforced` (runs today and is tested) or `proposed`. `check_register(POLICIES)` fails if an enforced row cites no test or a test file that doesn't exist. Run it in CI, so the register can't claim more than the code does.

| Field | Example |
|---|---|
| `id`, `name` | `TL-1`, "Write tools are refused for non-approver roles" |
| `mode` | `block`, `override`, `verify`, `approve`, `limit` |
| `enforced_at` | "Before each tool call (crewai hook)" |
| `implementation` | `guardrails.block_tools` |
| `evidence` | "audit.jsonl TOOL_BLOCK rows" |
| `tests` | `["tests/test_guardrails.py"]` |
| `status` | `enforced` or `proposed` |

Reviewers can read this table directly. Generating it from the same data the code uses keeps it from going stale.

---

## 8. Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| "Never delete records" in the backstory, and the agent deleted records | A prompt is not a control | Remove the tool (section 4) or block it in a hook (section 3) |
| Blocked requests still cost tokens | Gate runs inside an agent or after planning | Gate in `route_turn` or the first `@start`, before any `Agent` is built |
| One user's role leaks into another's tool checks | Role read from a module global inside a process-wide hook | `contextvars.ContextVar` set per request |
| Hooks from one test break the next | Global hooks persist | `clear_all_global_hooks()` in a fixture |
| Gate blocks ordinary questions | Rules match words, not intent | Add a pass-through test for each false positive; tighten the pattern |
| Agent quotes a price no tool returned | Model arithmetic or memory | A tool computes; `verify_grounding` flags it |
| Grounding flags a value the user gave | User message left out of evidence | Include it, and attribute the value to the user |
| Approve wrote twice | No idempotency key; resume not refused when already answered | Key in the proposal; 409 on an answered interrupt |
| Register says "enforced" for a control nobody tested | Register edited by hand | `check_register` in CI |

---

## 9. Checklist

- [ ] Dangerous categories blocked in `route_turn` / first `@start`; zero LLM calls on a block (tested); ledger row written
- [ ] Each rule has a block test and ordinary questions have pass tests
- [ ] No agent holds a write tool (tested for every agent built); writes happen only in an approved flow route
- [ ] Remaining sensitive tools refused per role in a before-tool-call hook, with the role from a ContextVar
- [ ] Approvals: safe `default_outcome`, exact labels, idempotency key, separate approver role, expiry, ledger
- [ ] Every answer from data passes `verify_grounding` against that run's tool outputs plus the user message; `verified/total` shown
- [ ] Policy register as data; `check_register` passes in CI

---

## References

- [guardrails.py](references/guardrails.py): `SafetyGate`, `block_tools`, `verify_grounding`, `POLICIES`, `check_register`
- [test_guardrails.py](references/test_guardrails.py): offline tests (needs `stub_llm.py` from **test-crewai-project**)
- [source-receipts.md](references/source-receipts.md): the crewai source behind the hook and approval rows

Related skills:

- **build-chat-frontend**: approval cards as AG-UI interrupts, resume, 409 on a replayed decision
- **build-flow**: `@human_feedback`, persistence, routing
- **design-task**: task-level `guardrail=` functions and retries
- **evaluate-agent-app**: scenario tests that try injections and unsafe requests against the real endpoint
- **connect-tools-and-mcp**: writing the read and stage tools
