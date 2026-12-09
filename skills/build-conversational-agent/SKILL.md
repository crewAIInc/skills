---
name: build-conversational-agent
description: "Building experimental conversational standalone Agents on crewai 1.15.x: Agent(conversational=True), agent.handle_turn() per user message, agent.chat() REPL and chat(tui=True), stream_turn() via agent.as_flow(), one Agent per session, typed state (state=, agent_hidden_state, agent_readonly_state, external_editable_state, update_state/patch_state, current_state()), persisting and restoring a session with install_persistence, tool approval with tools_requiring_approval, HumanFeedbackPending and from_pending().resume(), tool results kept across turns and keep_across_turns, and `crewai create agent` projects (agent.json/agent.yaml/agent.py, load_agent_project). Use when building a chat assistant from a single Agent without writing a Flow, or when you see 'Agent conversations require conversational=True', 'An Agent conversation belongs to one session', 'An Agent conversation turn is already running', 'This conversation is waiting for a tool call's approval', 'No pending feedback context. Use from_pending()', 'needs a state model: set state=', 'state cannot declare the conversation's own fields', or 'current_state() is only available to tools during a turn'."
---

# Build a Conversational Standalone Agent

A single `Agent` that keeps a chat session: one `handle_turn()` call per user message, history kept for you, no Flow to write.

Verified against crewai 1.15.50 and 1.15.51 (2026-12-08/09) with an offline stub LLM, and used to build an IT helpdesk agent run live against `openai/gpt-6-luna`. Every behavior below was run, not read.
Docs: <https://docs.crewai.com/en/concepts/agents#conversational-agents-experimental> and <https://docs.crewai.com/en/guides/agents/standalone-agent-projects>.
**Experimental:** the docs say the contract may change before release. Run `crewai version` first and check the version gates:

| Feature | First release |
|---|---|
| `conversational=True`, `handle_turn()`, `chat()`, `as_flow()` | 1.15.36 |
| `crewai create agent`, `load_agent_project()` | 1.15.37 |
| `state=`, the three state lists, `current_state()`, `install_persistence()` | 1.15.46 |
| `tools_requiring_approval`, tool results kept across turns, `keep_across_turns` | 1.15.48 |

On an older release these keyword arguments are not errors; they do nothing (see section 9). On a newer one, re-check with the `ask-docs` skill.

`crewai version` reports the **global CLI**, which can be older than the crewai in the project. A global 1.15.39 CLI is too old for state and approvals, and the scaffold's dependency floor follows the CLI that wrote it (1.15.50 wrote `crewai>=1.15.50`). Upgrade the CLI (`uv tool upgrade crewai`) or scaffold with a newer one before `crewai create agent`. Check the project's own version with `uv run python -c "import crewai; print(crewai.__version__)"`.

---

## 1. Conversational Agent, conversational Flow, or `kickoff(messages=[...])`?

| You need | Use |
|---|---|
| A chat assistant that is one Agent with tools, maybe typed state and tool approvals | **Conversational Agent** (this skill) |
| Routing each turn to different handlers, crews or deterministic code, or several agents per turn | Conversational `Flow` (`build-flow` skill, `references/conversational-flows.md`) |
| One answer, and you already hold the history | `agent.kickoff(messages=[{"role": "user", ...}, {"role": "assistant", ...}, ...])` with no session |
| A batch job with no follow-up messages | `Agent.kickoff()` / `Crew.kickoff()` |

A conversational Agent is a conversational Flow under the hood: `agent.as_flow()` returns that Flow. So the Flow rules apply (session id = `state.id`, `HumanFeedbackPending`, persistence), but you never subclass `Flow`.

---

## 2. Minimal agent

```python
from crewai import LLM, Agent

agent = Agent(
    role="Assistant",
    goal="Help the user accurately.",
    backstory="A general-purpose assistant.",
    llm=LLM(model="openai/gpt-4.1-mini"),
    conversational=True,
)

agent.handle_turn("Remember that my project is Cedar Finch.")
reply = agent.handle_turn("What is my project's name?")
print(reply.raw)                                       # LiteAgentOutput, like kickoff()
print([m.role for m in agent.as_flow().state.messages])  # ['user', 'assistant', 'user', 'assistant']
```

- `handle_turn(message, **kwargs)` returns a `LiteAgentOutput` (`.raw`, `.messages`, usage), or a `HumanFeedbackPending` when a tool call waits for approval (section 6).
- kwargs go to `Flow.handle_turn`: `session_id=`, `state=` (section 5), plus kickoff options.
- The second turn's prompt holds the first turn's user message and reply. The agent's tools run with that history.
- `agent.kickoff(...)` and `kickoff_async(...)` stay **independent**, even with `conversational=True`: no history goes in, nothing is added to the session.
- Unless `verbose=True`, `handle_turn()` hides the console panels that `kickoff()` prints.
- Without `conversational=True`, `handle_turn()`, `chat()` and `as_flow()` raise `ValueError: Agent conversations require conversational=True`.

---

## 3. Terminal chat and streaming

```python
agent.chat()            # plain REPL; exits on "exit" / "quit", skips blank lines
agent.chat(tui=True)    # full terminal UI; needs an interactive terminal and the matching CLI
agent.chat(stream=False)
```

- Both modes take `session_id=`, `exit_commands=`, `stream=` and kwargs forwarded to `handle_turn()`.
- `prompt=`, `assistant_prefix=`, `input_fn=`, `output_fn=` and `skip_empty=` work only in the plain REPL. With `tui=True` they raise `ValueError`.
- Both modes stream tokens without `LLM(stream=True)`. `chat(stream=False)` or an explicit `LLM(stream=False)` turns streaming off. An explicit `chat(stream=True)` overrides the LLM setting.
- `output_fn` gets one string per turn, and the string includes `assistant_prefix` (`"\nAssistant: hey there"`).
- To test the REPL with no terminal: `agent.chat(input_fn=lambda _: next(lines), output_fn=out.append)`.

For your own transport (SSE, WebSocket), stream through the Flow. `Agent` has no `stream_turn` method:

```python
session = agent.as_flow().stream_turn(message, session_id=session_id)
for frame in session:          # StreamFrame objects: turn events, LLM tokens, ...
    send(frame)
result = session.result        # LiteAgentOutput once the iterator is exhausted
```

---

## 4. Sessions: one Agent per conversation

The session rules are enforced. Every row below raised exactly as shown:

| Situation | Result |
|---|---|
| First turn | Binds the Agent to that `session_id` (or a generated UUID, readable at `agent.as_flow().state.id`) |
| Same Agent, different `session_id` | `ValueError: An Agent conversation belongs to one session; create a new Agent for a different session` |
| Second turn while one is running on the same Agent (threads, REPL, streaming) | `RuntimeError: An Agent conversation turn is already running` |
| `copy.copy(agent)`, `agent.model_copy()` | A new, empty session; the copy never shares history |

So a server keeps **one Agent per session** and builds it from a factory:

```python
from threading import Lock

from crewai import Agent

_agents: dict[str, Agent] = {}
_agents_lock = Lock()


def build_agent() -> Agent:
    return Agent(role="Support assistant", goal="...", backstory="...",
                 llm="openai/gpt-4.1-mini", tools=[...], conversational=True)


def agent_for(session_id: str) -> Agent:
    with _agents_lock:
        if session_id not in _agents:
            _agents[session_id] = build_agent()
        return _agents[session_id]


def on_message(user_id: str, conversation_id: str, text: str) -> str:
    # user_id comes from your auth. Building the session id from it means a caller can
    # never open someone else's conversation by sending a guessed id.
    session_id = f"{user_id}:{conversation_id}"
    return agent_for(session_id).handle_turn(text, session_id=session_id).raw
```

- Overlapping messages on one session raise `RuntimeError`. Queue them, or return 409 and let the client retry.
- History lives in that Agent object. Evicting the Agent, restarting the process or running several workers loses it, unless the session is persisted (next section).
- With `tools_requiring_approval`, `handle_turn()` can return a `HumanFeedbackPending`, which has no `.raw`. Handling that safely needs a per-session lock that covers answers as well as messages (section 6). [references/serving-sessions.md](references/serving-sessions.md) has a tested session manager that does all of it.

---

## 5. Typed state and persistence

### 5.1 Persistence comes with `state=`

| Agent | Between processes |
|---|---|
| No `state=` | **Nothing is saved.** `as_flow().persistence` is `None`. Calling `install_persistence(...)` on it still saves no rows, and a fresh Agent with the same `session_id` starts empty (tested). |
| `state=SomeModel` | `@persist` is applied: the conversation and the state are saved after each turn, keyed by `session_id`. A fresh Agent with the same `session_id` restores both. |

The default store is SQLite `flow_states.db` in the per-project data directory, which is named after the **current working directory** (on macOS, `~/Library/Application Support/<cwd name>/`). Choose the store yourself on every Agent you build:

```python
from pydantic import BaseModel

from crewai import Agent
from crewai.flow.persistence import SQLiteFlowPersistence

DB = SQLiteFlowPersistence("/var/lib/myapp/chat.db")


class ChatState(BaseModel):
    pass  # an empty model is enough to turn persistence on


def build_agent() -> Agent:
    agent = Agent(role="...", goal="...", backstory="...", llm="openai/gpt-4.1-mini",
                  conversational=True, state=ChatState)
    agent.as_flow().install_persistence(DB)   # not `as_flow().persistence = DB`: saves ignore a plain assignment
    return agent
```

With a store installed, rows go only to that store. The default `flow_states.db` file is still created, and stays empty. An empty state model adds a short block to each prompt (the state instructions and an empty `## Conversation state` listing), and no state tools. Any custom `FlowPersistence` works in place of `SQLiteFlowPersistence`.

Two stateful Agents that use the same `session_id` with the same store share one conversation. Give every conversation its own id.

### 5.2 State the agent reads and changes

```python
from pydantic import BaseModel

from crewai import Agent


class Todo(BaseModel):
    text: str
    done: bool = False


class DeskState(BaseModel):
    user_id: str | None = None
    groups: list[str] = []
    plan_tier: str = "free"
    todos: list[Todo] = []


agent = Agent(
    role="Desk assistant",
    goal="Keep track of what the user needs to do",
    backstory="You are concise and accurate.",
    llm="openai/gpt-4.1-mini",
    conversational=True,
    state=DeskState,
    external_editable_state=["user_id", "groups", "plan_tier"],  # the caller may set these each turn
    agent_hidden_state=["user_id", "groups"],                    # the agent never sees these
    agent_readonly_state=["plan_tier"],                          # the agent sees these, can't change them
)
agent.handle_turn(
    "Add 'call Acme' to my todos.",
    session_id="desk-u-123",
    state={"user_id": "u-123", "groups": ["sales"], "plan_tier": "pro"},
)
print(agent.as_flow().state.todos)   # [Todo(text='call Acme', done=False)]
```

What happens on each turn:

- The caller's `state=` is applied first, and only for the fields in `external_editable_state`. Values for other fields are ignored silently: `state={"todos": []}` left the todos alone.
- The agent gets the visible fields, one line per path (`/todos/0: {...}`, `/plan_tier: "pro"  (read-only)`), in an `<application_data>` message placed just before the newest user message. That message is rebuilt every turn and never saved to `state.messages`.
- The agent gets two tools: `update_state` (replace whole fields) and `patch_state` (add, replace or remove at a path such as `/todos/0/done`, or `/todos/-` to append). When every field is hidden or read-only, it gets neither tool.
- Every change is validated against your model. A rejected change returns `Not updated: <reason>` to the agent.
- **`update_state` ignores `null`**, so it cannot clear a field. To clear one, the agent must call `patch_state` with `{"op": "replace", "path": "/ticket_draft", "value_json": "null"}`. Live, the model tried `update_state` and the field stayed set until the backstory spelled out the `patch_state` call.
- `update_state` only takes the fields the agent may change. A hidden or read-only field passed to it is dropped and the call still reports `"updated": true`. `patch_state` on one returns `Not updated: /department is read-only...` or, for a hidden field, `Not updated: there is no /employee_id in the state.`
- `value_json` is JSON text, so a string needs its own quotes (`"\"reconnected VPN\""`). Models sometimes send a bare string, get `Not updated: ... not valid JSON`, and retry.

Construction errors (pydantic `ValidationError`, a `ValueError` subclass):

| Mistake | Message |
|---|---|
| A state list without `state=` | `agent_hidden_state needs a state model: set state=` |
| A list names a missing field | `agent_hidden_state lists fields the state does not declare: nope` |
| The model declares a `ConversationState` field (`messages`, `id`, ...) | `state cannot declare the conversation's own fields: messages` |

### 5.3 Reading state from your tools

```python
from crewai.tools import BaseTool, current_state

ACCOUNTS = {"sales": ["Acme Corp", "Globex"], "finance": ["Initech payroll"]}


class ListMyAccounts(BaseTool):
    name: str = "list_my_accounts"
    description: str = "List the accounts the current user may see."

    def _run(self) -> str:
        state = current_state()            # a copy, including hidden fields and this turn's changes
        return ", ".join(a for g in state.groups for a in ACCOUNTS.get(g, []))
```

Changing the copy changes nothing. Outside a turn of a stateful conversational Agent, `current_state()` raises `RuntimeError: current_state() is only available to tools during a turn of a conversational Agent that declares a state`.

### 5.4 Security rules for state

- **Fields the agent can change are untrusted.** A user can talk the agent into writing anything there. Check them in your tools.
- Keep identity and permissions (`user_id`, `groups`) hidden or read-only, and set them **from your server on every turn**. They need `external_editable_state` for that, so they are also writable by whoever can call the turn. Never pass identity from a browser.
- Hidden is not secret. State is saved and appears in traces, and callers get hidden fields. Keep secrets out of state.
- Hiding has a cost: the agent cannot correct a user's false claim about a hidden field.
- **Don't return the saved state to clients as is.** `persistence.load_state(session_id)` and `as_flow().state` also hold the conversation's internals: `messages`, `answered_tool_calls` (tool results from the current approval), `current_user_message`, `events` and more, plus your hidden fields. Copy out only your own model's client-facing fields.

---

## 6. Tool approval

```python
from crewai import Agent
from crewai.flow import HumanFeedbackPending
from crewai.tools import BaseTool


class LogMeeting(BaseTool):
    name: str = "crm_log_meeting"
    description: str = "Log a meeting in the CRM."

    def _run(self, account: str) -> str:
        return f"logged {account}"


agent = Agent(
    role="Account assistant", goal="Keep the CRM up to date", backstory="You are concise.",
    llm="openai/gpt-4.1-mini",
    conversational=True,
    tools=[LogMeeting()],
    tools_requiring_approval=["crm_log_meeting"],   # with or without an MCP server prefix
)

result = agent.handle_turn("Log my Acme meeting", session_id="acct-1")

if isinstance(result, HumanFeedbackPending):
    call = result.context.method_output   # {'tool': 'crm_log_meeting', 'arguments': {'account': 'Acme'}}
    options = result.context.emit         # ['approve', 'reject']
    # ... show `call` to the person in the conversation, collect their answer ...
    resumed = type(agent.as_flow()).from_pending("acct-1")
    result = resumed.resume("approve")    # LiteAgentOutput: the tool ran once, the agent replied
```

That snippet is right for one person at a terminal. A server needs more: see "Serving approvals" below.

- Nothing runs when the agent calls a listed tool. The turn returns `HumanFeedbackPending`, and the pending call is saved (approvals turn persistence on, even without `state=`).
- **Resume with `type(agent.as_flow()).from_pending(session_id).resume(answer)`.** `agent.as_flow().resume(...)` raises `ValueError: No pending feedback context. Use from_pending() to restore a paused flow.` If you installed a store, pass it: `from_pending(session_id, DB)`.
- Answers: `"approve"` runs the saved call (never one sent with a message). `"reject"` runs nothing. Any other text runs nothing, and the agent gets those words as the user's message, so it can propose a changed call, which asks again.
- **Only the exact string `"approve"` approves** (surrounding whitespace is stripped; it is case-sensitive). `"Approve"`, `"yes"` and `"ok"` are free text: the call is declined. Map your UI's buttons or words to `"approve"` / `"reject"` yourself.
- After a free-text answer, the model may ask "Shall I submit it?" in plain text instead of calling the tool again with the change, so nothing waits for approval and nothing runs. Live, this happened until the backstory said: "If they answer with changes, apply them and call the tool again right away with the new arguments; they will be asked again. Do not ask for confirmation in text."
- A new `handle_turn()` on that session while a call waits raises `RuntimeError: This conversation is waiting for a tool call's approval; answer it with resume() before sending another message`. **That includes a new process**: a pending call left in the default store blocks the session id until someone answers it.
- After `resume()`, keep using `agent.handle_turn(...)`. The next turn restores the approved reply from the store. The Agent's own `as_flow().state` is stale until then.
- List **every** tool that changes something. When the model asks for several tools at once, the calls before the first listed tool already ran, and a reject does not undo them.
- Outside a conversation turn (one-shot `kickoff()`, an agent in a Crew or a Flow step), a listed tool never runs. The agent sees `crm_log_meeting needs a person's approval, which this run can't ask for, so it did not run.`
- This is not `@human_feedback` review. Only the person in the conversation answers it, and on AMP it creates no review-queue entry.
- `resume()` with nothing waiting raises `ValueError: No pending feedback found for flow_id: <session_id>`. To check, or to show a waiting call again after a restart: `loaded = store.load_pending_feedback(session_id)`, which returns `None` or `(state, context)`, and the call is `loaded[1].method_output`.
- `resume()` prints crewai's console panels (the Flow, plus the agent's role and backstory). `handle_turn()` hides them unless `verbose=True`, but `resume()` doesn't. Run it in `context = contextvars.copy_context(); context.run(set_suppress_console_output, True); context.run(resumed.resume, answer)`, with `from crewai_core.printer import set_suppress_console_output`.

### Serving approvals

The Agent's turn lock does not cover `from_pending(...).resume(...)`, which runs on a separate Flow instance. On a server this causes three bugs, each reproduced with the stub LLM:

| Bug | What happened | Guard |
|---|---|---|
| Double approve | Two concurrent `resume("approve")` calls (a double-click, a client retry) both loaded the pending call before either cleared it, and the tool ran twice: two tickets filed | One lock per session around `resume()` and `handle_turn()`; check `load_pending_feedback()` inside it |
| Message during an answer | A `handle_turn()` that arrived while a `resume()` ran was not blocked. The last write won, and the approved reply vanished from the saved history while its side effect stayed | The same per-session lock |
| Stale approval | The user answered call A with changes, the agent proposed call B, and a late "approve" meant for A approved B, which the user never saw | Send back the call that was shown with the answer, and resume only if it equals `loaded[1].method_output` |

The lock is per process. With several workers, route each session to one worker or use a shared lock. [references/serving-sessions.md](references/serving-sessions.md) has a tested session manager with all three guards.

---

## 7. Tool results across turns

From 1.15.48, later turns also see the native tool calls and results behind each of the 10 most recent replies, so the agent can reuse an id a tool returned. They are stored in each reply's `metadata`, not in the visible transcript. An LLM without native function calling uses text tool calls, and those are not kept.

To keep confidential output out of later turns, set `keep_across_turns = False`. The call stays and its result becomes a placeholder:

```python
class LookupCustomer(BaseTool):
    name: str = "lookup_customer"
    description: str = "Fetch a customer's record."
    keep_across_turns: bool = False
```

The stored tool result becomes `[Result withheld: this tool's output is not kept across turns.]`. **This does not cover the agent's reply.** If the agent quoted the value ("Your license key is JB-ENG-..."), that reply stays in `state.messages`, the store and every later prompt. When the value must not persist, have the tool deliver it out of band (email, a one-time link) and return only a confirmation.

---

## 8. Standalone agent projects

```bash
crewai create agent support_agent                   # agent.json (default)
crewai create agent support_agent --format yaml     # agent.yaml
crewai create agent support_agent --format python   # src/support_agent/agent.py exports `agent = Agent(...)`
cd support_agent && cp .env.example .env && crewai install
crewai run                                          # opens the chat UI (the scaffold sets conversational: true)
crewai run --inputs '{"messages":"What are the support hours?"}'   # one independent kickoff
```

The scaffold sets `conversational: true`, `llm: {model: openai/gpt-6-luna, api: responses}`, three example `custom:` tools in `tools/`, an empty `skills/` and `max_iter: 8`. `pyproject.toml` has `[tool.crewai] type = "agent"` and `definition = "agent.json"`. You write no `main.py`, Crew or Flow.

```python
from crewai.project import load_agent_project

agent = load_agent_project("./support_agent")   # builds the Agent; no API key needed to load
agent.handle_turn("Remember that my project is Cedar Finch.")
```

In JSON or YAML, `state` is a JSON Schema, and the three lists take its property names. Layout, tool references, `crewai tool add`, deploying and the managed `/chat/...` endpoints are in [references/agent-projects.md](references/agent-projects.md).

---

## 9. Testing offline

The `test-crewai-project` skill's `references/stub_llm.py` drives a conversational Agent with no key:

```python
from pydantic import BaseModel

from crewai import Agent
from crewai.flow import HumanFeedbackPending
from crewai.flow.persistence import SQLiteFlowPersistence
from crewai.tools import BaseTool
from stub_llm import StubLLM, prompt_text, tool_call


class Todos(BaseModel):
    todos: list[str] = []


class LogMeeting(BaseTool):
    name: str = "crm_log_meeting"
    description: str = "Log a meeting in the CRM."

    def _run(self, account: str) -> str:
        return f"logged {account}"


def test_remembers_across_turns():
    llm = StubLLM(responses=["Noted.", "Cedar Finch."])
    agent = Agent(role="A", goal="g", backstory="b", llm=llm, conversational=True)
    agent.handle_turn("My project is Cedar Finch.")
    assert agent.handle_turn("What is my project?").raw == "Cedar Finch."
    assert "Noted." in prompt_text(llm.calls[1])          # turn 2 saw turn 1


def test_state_tool(tmp_path):
    llm = StubLLM(responses=[tool_call("update_state", {"todos": ["call Acme"]}), "Added."])
    agent = Agent(role="A", goal="g", backstory="b", llm=llm, conversational=True, state=Todos)
    agent.as_flow().install_persistence(SQLiteFlowPersistence(str(tmp_path / "t.db")))
    agent.handle_turn("Add call Acme", session_id="t-1")
    assert agent.as_flow().state.todos == ["call Acme"]


def test_approval(tmp_path):
    db = SQLiteFlowPersistence(str(tmp_path / "t.db"))
    llm = StubLLM(responses=[tool_call("crm_log_meeting", {"account": "Acme"}), "Logged."])
    agent = Agent(role="A", goal="g", backstory="b", llm=llm, conversational=True,
                  tools=[LogMeeting()], tools_requiring_approval=["crm_log_meeting"])
    agent.as_flow().install_persistence(db)
    assert isinstance(agent.handle_turn("Log Acme", session_id="a-1"), HumanFeedbackPending)
    assert type(agent.as_flow()).from_pending("a-1", db).resume("approve").raw == "Logged."
```

- Give stateful and approval tests their own store (`tmp_path`) and unique session ids. Otherwise they write to the shared default database, and a pending approval from an earlier run blocks the next one.
- The stub uses text (ReAct) tool calls, so it cannot test section 7.

Check a parameter really exists before trusting it. `Agent` drops unknown keyword arguments without an error, so `conversational=True` on a release before 1.15.36 just does nothing:

```bash
uv run python -c "from crewai import Agent; print({f: f in Agent.model_fields for f in ['conversational','state','tools_requiring_approval']})"
```

---

## 10. Common mistakes

| Mistake | Fix |
|---|---|
| `agent.kickoff(...)` per chat message, expecting memory | `agent.handle_turn(...)`: `kickoff()` is independent even when conversational |
| One shared Agent for every user | One Agent per session (section 4) |
| Writing a `Flow` subclass just to chat with one agent | `Agent(conversational=True)`. Use a conversational Flow when turns need routing |
| `agent.stream_turn(...)` | `agent.as_flow().stream_turn(...)` |
| `as_flow().persistence = store` | `as_flow().install_persistence(store)` |
| Expecting a stateless agent to survive a restart | Declare `state=` (an empty model works) and install a store |
| `agent.as_flow().resume("approve")` after a pause | `type(agent.as_flow()).from_pending(session_id).resume("approve")` |
| Calling `.raw` on every `handle_turn()` result | With approvals it can be `HumanFeedbackPending`; check for it first |
| Passing the user's "yes" / "Approve" straight to `resume()` | Only the exact `"approve"` approves; normalize answers |
| `resume()` with no lock, or no check of which call is waiting | One lock per session around answers and messages; resume only the call the user saw |
| `update_state(field=None)` to clear a field | `patch_state` replace with `value_json` `"null"` |
| Returning `load_state()` to the client | Copy out your own client-facing fields |
| `keep_across_turns=False` for a secret the agent then repeats in its reply | Deliver the secret out of band; the reply is kept |
| Listing only the "dangerous" tool for approval | List every tool that changes something |
| `user_id` in an agent-writable field, or sent from the browser | Hidden or read-only, set by your server every turn |
| Secrets in state | State is saved and traced; keep secrets in tools and env |
| Tests sharing the default SQLite store | `install_persistence(SQLiteFlowPersistence(tmp_path / ...))` and unique session ids |

---

## References

- [Serving sessions](references/serving-sessions.md) - a tested multi-user session manager: one Agent per session, persistence, per-session locking, approvals bound to the call shown, typed errors
- [Agent projects](references/agent-projects.md) - `crewai create agent` layout, JSON/YAML/Python definitions, tools and skills, `load_agent_project`, deploy and the managed chat endpoints
- [Source receipts](references/source-receipts.md) - the crewai 1.15.50 source behind each claim, for re-checking after an upgrade

For related skills:

- **build-flow** - conversational Flows with routing (`references/conversational-flows.md`), `@persist`, `HumanFeedbackPending`
- **design-agent** - role, goal, backstory, LLM and tool choices for the agent itself
- **connect-tools-and-mcp** - custom tools and `mcps=[...]`, including the prefixed names `tools_requiring_approval` matches
- **test-crewai-project** - the stub LLM and offline test patterns
- **deploy-to-amp** - deploying the project
