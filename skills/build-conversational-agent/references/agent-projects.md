# Standalone agent projects

A project that defines one Agent and nothing else: no `main.py`, Crew, Flow or factory function. Experimental. It needs matching CLI and SDK builds, and managed deployments also need a compatible Enterprise runtime.

Scaffolds checked by running `crewai create agent` on crewai 1.15.50. Docs: <https://docs.crewai.com/en/guides/agents/standalone-agent-projects>.

---

## 1. Create and run

```bash
crewai create agent support_agent                   # JSON (default)
crewai create agent support_agent --format yaml
crewai create agent support_agent --format python
cd support_agent
cp .env.example .env                                 # set OPENAI_API_KEY for the default model
crewai install                                       # writes uv.lock; commit it
crewai run                                           # chat UI in a terminal (conversational: true)
crewai run --inputs '{"messages":"What are the support hours?"}'                    # one kickoff
crewai run --inputs '{"messages":[{"role":"user","content":"Use support_hours."}]}'  # history list
```

- `crewai run` opens the chat UI because the definition sets `conversational: true`. Set it to `false` and you only get independent kickoffs.
- `crewai run --inputs` is always one independent kickoff. Nothing carries over between runs.
- In a terminal, `crewai create agent` for JSON or YAML opens the same tool picker as `crewai create crew`. Run `crewai create agent ... < /dev/null` to skip the picker in scripts.
- `crewai create` runs `git init`.

---

## 2. Layout

JSON or YAML:

```text
support_agent/
├── agent.json            # or agent.yaml / agent.yml
├── pyproject.toml
├── .env.example
├── .gitignore
├── README.md
├── tools/
│   ├── __init__.py
│   ├── support_hours.py
│   ├── lookup_plan.py
│   └── support_checklist.py
└── skills/
    └── .gitkeep
```

Python (`--format python`): `src/<pkg>/agent.py` exports `agent = Agent(...)`. `tools/` and `skills/` live in `src/<pkg>/`, and the model comes from `MODEL` in `.env` (default `openai/gpt-6-luna`, `api="responses"`).

`pyproject.toml` (JSON scaffold):

```toml
[project]
dependencies = ["crewai>=1.15.50,<2.0.0"]

[tool.hatch.build.targets.wheel]
only-include = ["agent.json", "tools", "skills"]

[tool.crewai]
type = "agent"
definition = "agent.json"
```

When you rename or move the definition, update `definition` and `only-include` together. Without `definition`, discovery accepts exactly one of a root `agent.py`, `agent.json`, `agent.yml` or `agent.yaml`, or `src/<package>/agent.py`. Finding more than one is an error.

---

## 3. The definition

```json
{
  "conversational": true,
  "role": "General-purpose AI agent",
  "goal": "Help users accomplish tasks accurately using the available tools and skills.",
  "backstory": "# Identity\nYou are a general-purpose AI agent powered by CrewAI. ...",
  "llm": {"model": "openai/gpt-6-luna", "api": "responses"},
  "tools": ["custom:support_hours", "custom:lookup_plan", "custom:support_checklist"],
  "skills": ["./skills"],
  "max_iter": 8
}
```

- The keys are `Agent` constructor fields. Do not add a fixed `input` field: messages arrive at runtime.
- `custom:support_hours` loads the `BaseTool` subclass in `tools/support_hours.py`. Custom tools run Python when the project loads, so load only trusted projects.
- `skills/<name>/SKILL.md` (with `name` and `description` frontmatter) becomes a skill the agent can load with `load_skill`. Skill paths resolve against the project root.
- Typed state and approvals use the same keys as in Python. `state` is a JSON Schema:

```json
{
  "conversational": true,
  "state": {
    "type": "object",
    "properties": {
      "user_id": {"type": "string", "default": ""},
      "todos": {"type": "array", "items": {"type": "string"}, "default": []}
    }
  },
  "external_editable_state": ["user_id"],
  "agent_hidden_state": ["user_id"],
  "mcps": ["https://mcp.example.com/hubspot"],
  "tools_requiring_approval": ["crm_log_meeting"]
}
```

`load_agent_project()` turned that schema into a pydantic model with the fields `user_id` and `todos`, and `handle_turn(..., state={"user_id": "u1"})` set it.

---

## 4. Tools from the CLI

```bash
crewai tool add                                   # picker
crewai tool add SerperDevTool platform:gmail/send-email
crewai tool setup                                 # re-validate platform apps, e.g. after cloning
crewai install
```

`crewai tool add` appends to the definition's `tools`. When a tool needs it, it also changes the dependency to `crewai[tools]`. Platform apps are validated on AMP, and the Enterprise Action Auth Token is saved to `.env`. For Python projects, edit `agent.py` instead.

---

## 5. Load from Python

```python
from crewai.project import load_agent_project

agent = load_agent_project("./support_agent")
agent.handle_turn("Remember that my project is Cedar Finch.")
print(agent.handle_turn("What is my project's name?").raw)

one_off = load_agent_project("./support_agent").kickoff("What are the support hours?")
```

- Loading needs no provider key. The first LLM call does.
- Each call returns a new Agent with a new session. The one-Agent-per-session rules from SKILL.md section 4 apply.
- To test offline, replace the model after loading: `agent.llm = StubLLM(...)`.

---

## 6. Validate and deploy

```bash
crewai deploy validate
```

Run `crewai install` first: the agent import check uses `uv run --no-sync` and fails with `No module named 'crewai_core'` without a venv. For JSON and YAML, validation checks field names and tool references without running project code, **but not field values** (`"max_iter": "lots"` passed validate and failed at load), so also run `load_agent_project('.')` locally. A Python entrypoint is imported, so it runs. Validation never runs a kickoff. The archive includes the definition, tools, skills and `uv.lock`, and leaves out `.env` and `.venv`. Deployment, every validate result and the ZIP contents: the **deploy-to-amp** skill, `references/agent-projects.md`.

A managed deployment (with the compatible preview runtime) accepts:

```json
{"inputs": {"messages": "What are the support hours?"}}
```

and chat:

```http
POST /chat/start                        {}                                          -> session_id
POST /chat/<session_id>/message         {"message": "...", "stream": false}         -> kickoff_id
GET  /status/<kickoff_id>                                                           (poll until done)
GET  /chat/<session_id>/history
```

Poll `/status/<kickoff_id>` until a turn completes before you send the next message. Each turn gets a fresh Agent with the session's history. Session lifetime depends on the runtime's storage. Pending tool approvals need persistent flow storage that survives restarts and is shared by every worker. Without it, a waiting call is lost when a worker restarts. The docs list token streaming and restore/checkpoint as outside the preview's verified scope.
