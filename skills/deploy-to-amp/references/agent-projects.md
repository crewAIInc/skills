# Deploying standalone agent projects (`type = "agent"`)

A standalone agent project is one `Agent`, with no Crew, Flow or `main.py` (see the **build-conversational-agent** skill). It deploys through the same CLI paths as crews and flows. The difference is how validation and AMP find the agent.

Checked locally on crewai 1.15.51 on 2026-12-09. The three scaffolds (JSON, YAML, Python) and the IT helpdesk example were validated, broken on purpose and re-validated, and their deploy ZIPs were built and listed. **No AMP deployment was created for this page.** Rows marked *docs* come from the [standalone agent projects guide](https://docs.crewai.com/en/guides/agents/standalone-agent-projects), not a run. The docs call the feature experimental and say managed deployments need a compatible Enterprise runtime.

---

## 1. The pyproject markings

`crewai create agent <name> [--format json|yaml|python]` writes these. Keep them when you edit:

| Format | `[tool.crewai]` | Wheel contents |
|---|---|---|
| JSON (default) | `type = "agent"`, `definition = "agent.json"` | `[tool.hatch.build.targets.wheel] only-include = ["agent.json", "tools", "skills"]` |
| YAML | `type = "agent"`, `definition = "agent.yaml"` | `only-include = ["agent.yaml", "tools", "skills"]` |
| Python | `type = "agent"` only | No wheel table: hatchling ships `src/<pkg>/`, which holds `agent.py`, `tools/` and `skills/` |

The CLI also adds `project_id = "<uuid>"` to `[tool.crewai]`. `[project].dependencies` is `crewai>=<version of the CLI that scaffolded it>`, and that version must be 1.15.46 or later for `state=` and 1.15.48 or later for `tools_requiring_approval`.

How the definition is found (ran):

- With `definition` set, it must be one `.py`, `.json`, `.yml` or `.yaml` file inside the project. `definition = "../outside.json"` fails with `definition must resolve inside the project root`, and `agent.toml` fails too.
- With no `definition`, discovery accepts exactly one of a root `agent.json`, `agent.yaml`, `agent.yml` or `agent.py`, or `src/<pkg>/agent.py`. A lone `agent.json` passed. Adding `agent.yaml` beside it failed with `Multiple agent definitions found: agent.json, agent.yaml. Set [tool.crewai] definition to choose one.`
- A Python definition must export a module-level `agent = Agent(...)`. Renaming it to `bot` failed with `.../agent.py must export agent = Agent(...)`.
- When you rename the definition, change `definition` and `only-include` together. Otherwise the wheel ships without it.

**Wrong `type` gives errors that never mention agents** (ran, on a JSON agent project):

| `type` | Error |
|---|---|
| `"crew"` | `missing_agents_dir: Cannot find agents/ directory` |
| `"flow"` | `missing_src_dir: Missing src/ directory` |
| missing | `missing_src_dir: Missing src/ directory` |

If a project with `agent.json` gets crew- or flow-shaped errors, check `type` first.

---

## 2. `crewai deploy validate` on an agent project

Order of checks (from `crewai_cli/deploy/validate.py`, confirmed by the runs below):

1. `pyproject.toml` with `[project].name`.
2. Lockfile: `missing_lockfile` without `uv.lock` / `poetry.lock`.
3. `invalid_agent_definition` when the definition can't be resolved (section 1). Validation stops here.
4. Hatch wheel target: `hatch_wheel_target_missing` without `packages` / `only-include` and without `src/<pkg>/`.
5. Import check, run as `uv run --no-sync python ...` in the project:
   - JSON / YAML: `validate_agent_definition()` checks field **names**, tool references and paths. It doesn't build the Agent.
   - Python: `load_agent_project()` imports `agent.py`, which runs your module code, and loads `.env` first.
6. Env-var hints, then the crewai-version-versus-lockfile check.

What it caught, and what it missed (ran):

| Change | Result |
|---|---|
| Fresh scaffold, before `crewai install` | `missing_lockfile`, **and** `import_failed: ModuleNotFoundError: No module named 'crewai_core'`. `--no-sync` made an empty `.venv` and never installed into it |
| After `crewai install` (`uv sync`) | `Pre-deploy validation passed.` for JSON, YAML and Python |
| `"not_a_field": 1` in agent.json | `import_failed ... JSONProjectValidationError ... unsupported field(s): not_a_field` |
| `"custom:missing_tool"` in `tools` | `import_failed ... custom tool 'custom:missing_tool' not found: expected .../tools/missing_tool.py` |
| `import not_a_module` in a Python agent | `import_failed ... ModuleNotFoundError: No module named 'not_a_module'` |
| **`"max_iter": "lots"` in agent.json** | **Passed.** `load_agent_project('.')` then failed: `JSONProjectError ... validation failed: 1 validation error for Agent max_iter`. The deployment would fail at runtime |

So for JSON and YAML, validate is not enough. Before you deploy, also build the agent locally:

```bash
crewai install
crewai deploy validate
uv run python -c "from crewai.project import load_agent_project; load_agent_project('.'); print('ok')"
```

Loading needs no provider key. To also make one real call: `crewai run --inputs '{"messages":"ping"}'`.

---

## 3. What gets uploaded

`crewai deploy create` and `crewai deploy push` have no agent-specific code. `type` only selects the validation path, and AMP reads it from the uploaded `pyproject.toml`. The three deploy paths, the env-var re-send from `.env`, and org selection all work as in the main SKILL.md.

A ZIP deploy contains (ran, building the ZIP locally with `crewai_cli.deploy.archive.create_project_zip` and not uploading it):

- the files git tracks, plus untracked files that `.gitignore` doesn't ignore (`git ls-files --cached --others --exclude-standard`). From the source: a project that isn't a git repo uploads every file
- minus `.env` (while `.env.example` and `.env.sample` stay), `.venv`, `venv`, `env`, `.crewai`, `.git`, `build`, `dist`, caches and `*.pyc`

The JSON scaffold's ZIP held `agent.json`, `pyproject.toml`, `uv.lock`, `tools/*.py`, `skills/.gitkeep`, `README.md`, `.env.example` and `.gitignore`. A `.env` and an ignored `notes.local` were left out. The helpdesk example's ZIP also carried `tests/` and `scripts/`: anything not ignored goes up, so ignore what shouldn't.

`.crewai/` is never uploaded, so a local SQLite session store kept there (as in the helpdesk example) stays local.

---

## 4. After the deploy (*docs*)

These steps come from the docs and were not run for this page:

- Provider and tool keys go on the deployment as env vars, exactly as for crews (main SKILL.md section 4). `.env` is not uploaded.
- One-shot runs use the usual `POST /kickoff` with `{"inputs": {"messages": "What are the support hours?"}}`. `messages` may also be a role/content list. Polling `/status/<kickoff_id>` works as in the **call-deployed-crew** skill.
- Conversations, when the runtime is a compatible experimental Enterprise one:

  ```http
  POST /chat/start                    {}                                       -> session_id
  POST /chat/<session_id>/message     {"message": "...", "stream": false}      -> kickoff_id
  GET  /status/<kickoff_id>                                                    (poll until done)
  GET  /chat/<session_id>/history
  ```

  Wait for each message's `/status/<kickoff_id>` to finish before you send the next. Each turn runs a fresh Agent with the session's history. Separate sessions have separate histories.
- Tool approvals (`tools_requiring_approval`) are answered in chat on AMP, for managed agents only. A waiting call lives in the deployment's flow storage, so workers need persistent storage that survives restarts and redeploys, shared when there is more than one worker. Without it, a waiting call is lost on restart.
- The docs list token streaming and restore/checkpoint as outside the preview's verified scope.

---

## 5. Checklist

- [ ] `[tool.crewai] type = "agent"`; `definition` set (JSON/YAML) and matching `only-include`, or `src/<pkg>/agent.py` exporting `agent = Agent(...)` (Python)
- [ ] Exactly one definition file, inside the project
- [ ] crewai floor in `[project].dependencies` covers the features used (state 1.15.46+, approvals 1.15.48+)
- [ ] `crewai install` run, `uv.lock` committed
- [ ] `crewai deploy validate` passes **and** `load_agent_project('.')` builds the agent
- [ ] `.gitignore` covers tests, scripts and data you don't want uploaded
- [ ] Provider keys set as deployment env vars; `llm` named explicitly in the definition
- [ ] With approvals: persistent, shared flow storage on the deployment
