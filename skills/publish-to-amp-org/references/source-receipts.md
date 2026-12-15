# Source receipts

The installed crewai **1.15.52** source behind each verified row. Paths are relative to `site-packages/`. Line numbers drift between releases, so search for the symbol after an upgrade. Rows marked *observed* in the skill are not in the package and have no receipt here.

## Skills

| Claim | Source |
|---|---|
| `crewai skill publish [--org] [--force]` | `crewai_cli/cli.py` (`skill_publish`, `@skill.command(name="publish")`) |
| Must run where `SKILL.md` exists | `crewai_cli/skills/main.py:224` (`publish`), first check |
| Git: fetches, then refuses when not synced; a folder outside git is allowed; `--force` skips | `crewai_cli/skills/main.py:240-275` (`is_synced` at 262) |
| Version read from `metadata.version`; the error text says "'version' field" | `crewai_cli/skills/main.py:280-297` (message at 295); `test_publish_checks.py::test_skill_publish_needs_metadata_version_not_top_level_version` |
| Needs an org: "No organisation set" | `crewai_cli/skills/main.py:303` |
| Always org-scoped, no public option | `crewai_cli/skills/main.py:224` docstring |
| Attach with `skills:` refs `@<org-uuid>/<handle>@<version>`; `load_skills`; resolution order | `crewai_cli/templates/AGENTS.md:114`; `crewai/skills/loader.py:210` |

## Tools

| Claim | Source |
|---|---|
| `crewai tool publish [--public/--private] [--force]`, private by default | `crewai_cli/cli.py` (`tool_publish`: `--public` flag_value True, default False) |
| Git sync check unless `--force` | `crewai_cli/tools/main.py:106` |
| Project version required | `crewai_cli/tools/main.py` (`get_project_version(require=True)` in `publish`) |
| Discovery reads `__all__` from `src/**/__init__.py`; only `BaseTool` subclasses and `@tool` functions | `crewai/utilities/project_utils.py:283` (`extract_available_exports`), `:342-371`; `test_publish_checks.py::test_tool_discovery_*` |
| Builds with `uv build --sdist`; the org index credentials are injected for `[tool.uv.sources]` indexes | `crewai_cli/tools/main.py:157, 164` |

## Agents

| Claim | Source |
|---|---|
| `Agent(from_repository=...)` | `crewai/agent/core.py:477, 523` |

## A2A

| Claim | Source |
|---|---|
| `A2AServerConfig` fields and defaults (`version="1.0.0"`, `skills=[]`, streaming on, `auth=None`) | `crewai/a2a/config.py:552` onward |
| Empty `skills` are derived from tools, using the tool description | `crewai/a2a/utils/agent_card.py:426` (`_tool_to_skill`), `:485` (`_agent_to_agent_card`); `test_publish_checks.py::test_auto_derived_card_copies_tool_docstrings_and_has_no_auth` |
| Card path `/.well-known/agent-card.json`, RPC path `/a2a` | `crewai/a2a/config.py:213-227` (`JSONRPCServerConfig`) |
| Server auth schemes | `crewai/a2a/auth/server_schemes.py:139-749`, exported from `crewai/a2a/auth/__init__.py` |
| `crewai[a2a]` extra (`a2a-sdk~=0.3.10`); resolves on Python 3.13 | `crewai-1.15.52.dist-info/METADATA`; `uv pip install --dry-run "crewai[a2a]==1.15.52"` on 3.13 |
