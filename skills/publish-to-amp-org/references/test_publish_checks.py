"""Offline checks behind the publish-to-amp-org skill (no login, no network).

    pip install "crewai[a2a]==1.15.52" pytest
    pytest -q test_publish_checks.py

Needs stub_llm.py (test-crewai-project) next to this file for the A2A tests.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")

import pytest

def publish_skill(cwd, home):
    """Run the CLI's own `SkillCommand.publish()` checks. The `crewai skill publish` entry point
    asks for `crewai login` first; the checks below come after that and need no network."""
    code = "from crewai_cli.skills.main import SkillCommand; object.__new__(SkillCommand).publish()"
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def write_skill(d: Path, frontmatter: str) -> None:
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\n{textwrap.dedent(frontmatter).strip()}\n---\n\n# Body\n")


# -- crewai skill publish -------------------------------------------------------------


def test_skill_publish_needs_metadata_version_not_top_level_version(tmp_path):
    write_skill(tmp_path / "s1", "name: my-skill\ndescription: d\nversion: 1.0.0\n")
    r = publish_skill(tmp_path / "s1", tmp_path / "home")
    assert r.returncode == 1
    assert "must include a 'version' field" in r.stdout + r.stderr  # although `version` IS there


def test_skill_publish_with_metadata_version_reaches_org_check(tmp_path):
    write_skill(tmp_path / "s2", "name: my-skill\ndescription: d\nmetadata:\n  version: 1.0.0\n")
    r = publish_skill(tmp_path / "s2", tmp_path / "home")
    assert r.returncode == 1
    assert "No organisation set" in r.stdout + r.stderr  # frontmatter accepted; needs `crewai org switch`


# -- crewai tool publish: discovery --------------------------------------------------


def make_tool_project(root: Path, with_all: bool) -> None:
    pkg = root / "src" / "my_tools"
    pkg.mkdir(parents=True)
    (pkg / "tool.py").write_text(textwrap.dedent('''
        from crewai.tools import BaseTool
        class OrderLookup(BaseTool):
            name: str = "order_lookup"
            description: str = "Look up an order by id."
            def _run(self, order_id: str) -> str:
                return order_id
    '''))
    exports = '__all__ = ["OrderLookup"]\n' if with_all else ""
    (pkg / "__init__.py").write_text("from .tool import OrderLookup\n" + exports)


def discover(root: Path):
    code = "from crewai.utilities.project_utils import extract_available_exports as e; print([x['name'] for x in e()])"
    return subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)


def test_tool_discovery_requires_dunder_all(tmp_path):
    make_tool_project(tmp_path / "no_all", with_all=False)
    r = discover(tmp_path / "no_all")
    assert r.returncode == 1 and "No __all__ defined" in r.stdout + r.stderr


def test_tool_discovery_finds_exported_basetool(tmp_path):
    make_tool_project(tmp_path / "ok", with_all=True)
    r = discover(tmp_path / "ok")
    assert r.returncode == 0 and "OrderLookup" in r.stdout


# -- A2A agent cards ---------------------------------------------------------------


@pytest.fixture()
def contract_tool():
    from crewai.tools import tool

    @tool("lookup_contract")
    def lookup_contract(contract_id: str) -> str:
        """Look up a contract in the Initech procurement database."""
        return "{}"

    return lookup_contract


def test_auto_derived_card_copies_tool_docstrings_and_has_no_auth(contract_tool):
    from crewai import Agent
    from crewai.a2a import A2AServerConfig
    from crewai.a2a.utils.agent_card import _agent_to_agent_card
    from stub_llm import StubLLM

    agent = Agent(role="Contracts analyst", goal="g", backstory="b", tools=[contract_tool], llm=StubLLM(), a2a=A2AServerConfig())
    card = _agent_to_agent_card(agent, "https://example.invalid")
    assert card.skills[0].description == "Look up a contract in the Initech procurement database."
    assert card.security in (None, []) and not card.security_schemes


def test_explicit_skills_replace_derived_ones(contract_tool):
    from a2a.types import AgentSkill
    from crewai import Agent
    from crewai.a2a import A2AServerConfig
    from crewai.a2a.utils.agent_card import _agent_to_agent_card
    from stub_llm import StubLLM

    cfg = A2AServerConfig(
        name="Contracts analyst",
        description="Answers questions about contract terms.",
        skills=[AgentSkill(id="contract-qa", name="Contract Q&A", description="Answers questions about contract terms.", tags=["contracts"])],
    )
    agent = Agent(role="Contracts analyst", goal="g", backstory="b", tools=[contract_tool], llm=StubLLM(), a2a=cfg)
    card = _agent_to_agent_card(agent, "https://example.invalid")
    assert [s.id for s in card.skills] == ["contract-qa"]
    assert "Initech" not in card.model_dump_json()
