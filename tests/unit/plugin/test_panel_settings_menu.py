"""Regression tests for the panel's Settings menu entry (issue #346).

wxWidgets on macOS hides menu items that use the stock preferences id and
merges them into the application menu.  The plugin panel is a ``wx.Frame``
owned by the KiCad host process, so on macOS the item vanished from Server.
wxPython is not installed here, so these tests pin the contract on source AST
and on the docs.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PANEL = _REPO_ROOT / "kicad_plugin" / "ui" / "panel.py"
_TREE = ast.parse(_PANEL.read_text(encoding="utf-8"), filename=str(_PANEL))
_DOCS = ("README.md", "README_CN.md", "kicad_plugin/README.md")
_SKIPPED_DOC_DIRS = {".git", ".venv", "node_modules"}


def _function(name: str) -> ast.FunctionDef:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"panel.py has no function named {name}")


def _calls_on(node: ast.AST, owner: str, method: str) -> list[ast.Call]:
    """Every ``<owner>.<method>(...)`` call inside *node*."""
    return [
        sub
        for sub in ast.walk(node)
        if isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Attribute)
        and sub.func.attr == method
        and isinstance(sub.func.value, ast.Name)
        and sub.func.value.id == owner
    ]


def _self_attr(node: ast.expr) -> str | None:
    """``self._foo`` -> ``"_foo"``; anything else -> ``None``."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.attr if node.value.id == "self" else None
    return None


def _normalise(text: str) -> str:
    """Drop markdown emphasis and collapse whitespace for menu-path comparison."""
    return " ".join(text.replace("*", "").split())


def test_settings_menu_id_is_generated_not_a_stock_constant() -> None:
    assignments = [
        node
        for node in ast.walk(_function("_build_ui"))
        if isinstance(node, ast.Assign)
        and any(_self_attr(target) == "_menu_settings_id" for target in node.targets)
    ]

    assert len(assignments) == 1, "expected exactly one self._menu_settings_id assignment"
    value = assignments[0].value
    assert isinstance(value, ast.Call), "the settings id must be generated, not a stock wx.ID_*"
    assert ast.unparse(value.func) == "wx.NewIdRef"


def test_settings_menu_item_uses_plugin_owned_id() -> None:
    appends = [
        call
        for call in _calls_on(_function("_build_ui"), "server_menu", "Append")
        if len(call.args) == 2
        and isinstance(call.args[1], ast.Constant)
        and "Settings" in call.args[1].value
    ]
    assert len(appends) == 1, "the Server menu must append exactly one Settings item"
    assert _self_attr(appends[0].args[0]) == "_menu_settings_id"


def test_settings_handler_binds_the_same_id() -> None:
    binds = [
        call
        for call in _calls_on(_function("_build_ui"), "self", "Bind")
        if len(call.args) == 2 and _self_attr(call.args[1]) == "_on_settings"
    ]
    assert len(binds) == 1, "expected a single self.Bind(..., self._on_settings, ...) call"
    bound_id = next(kw.value for kw in binds[0].keywords if kw.arg == "id")
    assert _self_attr(bound_id) == "_menu_settings_id"


def test_panel_no_longer_uses_the_stock_preferences_id() -> None:
    stock_ids = [
        node
        for node in ast.walk(_TREE)
        if isinstance(node, ast.Attribute)
        and node.attr == "ID_PREFERENCES"
        and isinstance(node.value, ast.Name)
        and node.value.id == "wx"
    ]

    assert stock_ids == []


@pytest.mark.parametrize("relative_path", _DOCS)
def test_docs_reference_the_server_settings_menu(relative_path: str) -> None:
    text = _normalise((_REPO_ROOT / relative_path).read_text(encoding="utf-8"))
    assert "Server → Settings" in text
    assert "Options → Settings" not in text


def _md_files() -> list[Path]:
    """Repository docs: top-level ``*.md`` plus everything under ``docs/``."""
    nested = sorted(
        path
        for path in (_REPO_ROOT / "docs").rglob("*.md")
        if not _SKIPPED_DOC_DIRS.intersection(path.relative_to(_REPO_ROOT).parts)
    )
    return sorted(_REPO_ROOT.glob("*.md")) + nested


def test_no_doc_references_the_removed_options_menu() -> None:
    offenders = [
        path.relative_to(_REPO_ROOT).as_posix()
        for path in _md_files()
        if "Options → Settings" in _normalise(path.read_text(encoding="utf-8"))
    ]

    assert offenders == []
