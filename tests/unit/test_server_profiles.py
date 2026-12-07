"""Server profile tool-set tests.

Pins which tools each server profile exposes: the plugin profile
(``KICAD_MCP_PROFILE=plugin``, used by the KiCad plugin) must include the
``get_project_structure`` query tool the LLM uses to plan cross-file
operations, while the full-profile management tools (``list_projects`` /
``open_project``) stay out of it. Tools are the only MCP primitive either
profile advertises; prompts, resources and resource templates are gone.
"""

import asyncio

import pytest

from kcaa.server import ServerProfile, create_server


def _tool_names(profile: ServerProfile) -> set[str]:
    return {tool.name for tool in asyncio.run(create_server(profile=profile).list_tools())}


@pytest.fixture(autouse=True)
def _clear_profile_env(monkeypatch):
    """The suite must not inherit a KICAD_MCP_PROFILE override."""
    monkeypatch.delenv("KICAD_MCP_PROFILE", raising=False)


def test_plugin_profile_exposes_project_structure_only():
    server = create_server("plugin")
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert "get_project_structure" in names
    assert "list_projects" not in names
    assert "open_project" not in names
    assert asyncio.run(server.list_prompts()) == []
    assert asyncio.run(server.list_resources()) == []
    assert asyncio.run(server.list_resource_templates()) == []


def test_full_profile_registers_all_project_tools():
    names = _tool_names("full")
    for tool in ("get_project_structure", "list_projects", "open_project"):
        assert tool in names


def test_full_profile_advertises_tools_without_prompts_or_resources():
    server = create_server("full")
    assert asyncio.run(server.list_prompts()) == []
    assert asyncio.run(server.list_resources()) == []
    assert asyncio.run(server.list_resource_templates()) == []

    full_names = {tool.name for tool in asyncio.run(server.list_tools())}
    plugin_names = _tool_names("plugin")
    # The full profile keeps every plugin tool and adds the management tools
    # the existing profile comparison leaves out of the plugin.
    assert plugin_names < full_names
    assert {"list_projects", "open_project"} <= full_names - plugin_names
