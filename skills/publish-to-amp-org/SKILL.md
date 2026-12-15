---
name: publish-to-amp-org
description: "Sharing reusable CrewAI pieces through a CrewAI AMP organization and exposing agents to other systems: `crewai skill publish` (SKILL.md frontmatter needs name and metadata.version, git must be synced or --force, always org-scoped), `crewai skill search|install|list` and attaching skills with `skills:` refs or load_skills, `crewai tool publish --private|--public` (tools found only through __all__ in src/**/__init__.py, `uv build --sdist` must succeed), installing private tools, loading Agent Repository agents with Agent(from_repository=...), and exposing a crew or agent over A2A with A2AServerConfig (agent card, explicit AgentSkill entries, auth schemes). Use when publishing a tool, skill or agent for teammates, when `crewai skill publish` says 'must include a version field', when `crewai tool publish` finds no tools or the build fails, when a private tool install gets 401, or when setting up A2A agent cards."
---

# Publish to an AMP Organization

How to publish skills and tools so teammates can reuse them, how to load what the organization already has, and how to expose an agent to other systems over A2A without leaking what it does internally.

Verified against crewai 1.15.52 on 2026-12-15 from the CLI and A2A source, with offline tests (`references/test_publish_checks.py`: 6 tests, no login or network).
Rows marked *observed* come from publishing to a real organization with crewai 1.15.50 in December 2026.
Run `crewai version` first. If the major or minor version differs, re-check with `crewai <command> --help` and the **ask-docs** skill.

> Publishing writes to the organization, and everyone in it can then use what you published. Get the owner's go-ahead before running any publish command, and confirm which org is active with `crewai org current`. The org selection is machine-wide (the **deploy-to-amp** skill).

---

## 1. Check what the org already has

The `AGENTS.md` that `crewai create` writes says to look before building:

| Already on AMP | Use it with |
|---|---|
| Integrations (Gmail, Slack, HubSpot, Salesforce, Jira, Notion, GitHub...) | `apps:` on the agent instead of writing an API client |
| Skills | `crewai skill search [query]`, then attach (section 2) |
| Repository agents | `Agent(from_repository="<handle>")` |
| Tools | `crewai tool install <name>` |

`crewai skill list` shows only skills installed on this machine. `crewai skill search` lists the organization's.

---

## 2. Skills: `crewai skill publish`

An AMP skill is a folder with a `SKILL.md`, the same format as this repository's skills.

```markdown
---
name: refund-policy
description: How we decide refunds: thresholds, evidence, wording.
metadata:
  version: 1.0.0
---
```

```bash
crewai create skill refund-policy     # scaffold, or write the folder yourself
cd refund-policy
crewai org current                    # the skill goes to this org
crewai skill publish                  # or: --org <slug>
```

| Rule (1.15.52) | Failure it prevents |
|---|---|
| Run it **inside** the skill folder | `No SKILL.md found in current directory` |
| `name` in the frontmatter | `SKILL.md frontmatter must include a 'name' field` |
| The version goes under **`metadata.version`**. A top-level `version:` is ignored | `SKILL.md frontmatter must include a 'version' field before publishing.`, even though a `version` field is there (tested) |
| If the folder is in a git repo, commit, push and pull first. The command fetches and refuses if the branch is out of sync; `--force` skips the check | `Local changes need to be resolved before publishing` |
| An org must be selected | `No organisation set. Run crewai org switch <org_id> first` |
| No public option: skills are always scoped to the publishing org | - |
| *Observed:* the platform ran security checks at publish | A skill containing secrets or unsafe instructions can be rejected. Keep customer names and data out of shared skills |

Bump `metadata.version` for every change you publish. Agents pin versions.

**Using an org skill in a project**: attach it under the agent's `skills:` as `"@<org-uuid>/<handle>@<version>"`, or load it into every prompt with `skills=load_skills([...])` (`from crewai.skills import load_skills`). Skills resolve from `./skills/<handle>/`, then `~/.crewai/skills/`, then a download. `crewai skill install @<org>/<handle>` fetches one ahead of time.

---

## 3. Tools: `crewai tool publish`

```bash
crewai create tool order-tools
# write the tools, export them, commit, push
crewai tool publish            # private to the org (the default)
crewai tool publish --public   # visible beyond the org: only with explicit approval
```

| Rule (1.15.52) | Failure it prevents |
|---|---|
| Export every tool in `__all__` of an `__init__.py` under `src/` | Discovery reads only `__all__`. Without it: `Warning: No __all__ defined in src/<pkg>/__init__.py` and exit 1 (tested) |
| Export `BaseTool` subclasses or `@tool` functions | Anything else is not listed |
| `uv build --sdist` succeeds locally. Add a `[build-system]` table (hatchling works) | `Project build failed. Please ensure that the command uv build --sdist completes successfully.` |
| `pyproject.toml` has a `version` | `get_project_version(require=True)` fails before publishing |
| Commit and push first (`--force` skips the git check) | The same out-of-sync refusal as skills |
| *Observed:* commit `uv.lock` | Discovery failed until the lockfile was in the repo |
| *Observed:* one `BaseTool` class per function, with a typed `args_schema` | The Tool Repository then shows each function and its arguments separately. One class that switches on an argument shows up as one opaque tool |

**Installing a private tool**: the org's private package index needs credentials the CLI injects. Inside a project, use `crewai install` (or `.venv/bin/crewai install`). *Observed:* a bare `uv sync` / `uv run` against the private index got **401**.

How to write the tools themselves (`args_schema`, caching, failures) is in the **connect-tools-and-mcp** skill.

---

## 4. Agents: the Agent Repository

- **Load** a repository agent with `Agent(from_repository="<handle>")`. It brings the role, goal, backstory and tools defined on AMP.
- **Publish:** *observed* — there is no CLI command. Agents are created in the AMP web UI's Agent Repository form. Generate the field values (role, goal, backstory, tool names) from your project's `agents.yaml` with a script and paste them, so the repository copy matches the code instead of being retyped.

---

## 5. A2A: exposing an agent to other systems

Install the extra: `uv add "crewai[a2a]"` (resolves on Python 3.10 to 3.13 with 1.15.52). Give the agent an `A2AServerConfig`:

```python
from a2a.types import AgentSkill
from crewai import Agent
from crewai.a2a import A2AServerConfig
from crewai.a2a.auth import SimpleTokenAuth

analyst = Agent(
    role="Contracts analyst",
    goal="Answer questions about contract terms",
    backstory="...",
    tools=[lookup_contract],
    a2a=A2AServerConfig(
        name="Contracts analyst",
        description="Answers questions about contract terms.",
        skills=[AgentSkill(id="contract-qa", name="Contract Q&A",
                           description="Answers questions about contract terms.", tags=["contracts"])],
        auth=SimpleTokenAuth(),          # token from AUTH_TOKEN env var if not passed
    ),
)
```

| Rule | Why (verified on 1.15.52) |
|---|---|
| **Always set `skills=` explicitly** | Left empty, skills are derived from the agent's tools, and each tool's **docstring is copied verbatim** onto the public card. A docstring naming a customer, a database or an internal system is published (tested) |
| **Set `auth=`** (`SimpleTokenAuth`, `APIKeyServerAuth`, `OIDCAuth`, `OAuth2ServerAuth`, `EnterpriseTokenAuth`, `MTLSServerAuth` in `crewai.a2a.auth`) | `security` and `security_schemes` are empty by default |
| Set `name` and `description` | Otherwise derived from the role and goal |
| Bump `version` (default `"1.0.0"`) when behaviour changes | Clients cache cards |
| The card is served at `/.well-known/agent-card.json`, and JSON-RPC at `/a2a` | Defaults of `JSONRPCServerConfig`. Override them there |

The agent card is public metadata. Review it the way you would review a public README. To see exactly what the card will contain before deploying, build it with the same helper the tests use (`crewai.a2a.utils.agent_card._agent_to_agent_card`, a private function) and read the JSON.

*Observed on AMP (1.15.50):* a deployment exposed a crew-level card at `/.well-known/agent-card.json` and one per agent at `/a2a/agents/{role}/.well-known/agent-card.json`. The docs called A2A on AMP an early release at the time. Check the current docs before promising it to a customer.

---

## 6. Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| `must include a 'version' field` with `version: 1.0.0` in the frontmatter | The CLI reads `metadata.version` | Move it under `metadata:` |
| `Local changes need to be resolved before publishing` | Uncommitted, unpushed or behind remote | Commit, push, pull; or `--force` when the folder is intentionally not synced |
| `crewai tool publish` lists no tools | Tools not in `__all__` | Export them in `src/<pkg>/__init__.py` |
| `Project build failed ... uv build --sdist` | No `[build-system]`, or the package doesn't build | Add hatchling, run `uv build --sdist` until it works |
| Private tool install 401 | Plain `uv` without the CLI's index credentials | `crewai install` |
| Published to the wrong org | Machine-wide org selection changed in another project | `crewai org current` before every publish |
| A2A card shows internal names | Skills auto-derived from tool docstrings | Explicit `AgentSkill` entries |
| Anyone can call the A2A endpoint | No `auth=` | Add a server auth scheme |
| A teammate's agent still uses the old skill | Skill pinned to an older `@version` | Bump `metadata.version` and update the ref |

---

## 7. Checklist

- [ ] Searched the org first (`crewai skill search`, integrations, repository agents)
- [ ] Owner approved the publish; `crewai org current` is the intended org
- [ ] Skill: `name`, `description`, `metadata.version`; no customer data or secrets; git synced
- [ ] Tool: exported in `__all__`; `uv build --sdist` works; `uv.lock` committed; private unless approved otherwise
- [ ] A2A: explicit `skills`, `name`, `description`; `auth=` set; card JSON reviewed before deploy
- [ ] Teammates told the ref (`@<org>/<handle>@<version>`) and how to attach it

---

## References

- [test_publish_checks.py](references/test_publish_checks.py): skill frontmatter rules, tool discovery, A2A card contents (needs `stub_llm.py` from **test-crewai-project**)
- [source-receipts.md](references/source-receipts.md): the CLI and A2A source behind each verified row

Related skills:

- **connect-tools-and-mcp**: writing the tools you publish
- **deploy-to-amp**: org selection, deploying the project that serves an A2A endpoint
- **govern-agent-actions**: what must not be on a public card or in a shared skill
- **ask-docs**: current AMP docs for repository agents and A2A
