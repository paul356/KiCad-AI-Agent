"""
Unit tests for schematic symbol group placement tools.

Tests use a fixture derived from the integration test schematic
(tests/unit/tools/fixtures/tools_test.kicad_sch) which contains
8 placed symbols: R1-R7, C1.

Tools tested:
  1. assign_symbols_to_group
  2. list_symbol_groups
  3. get_symbol_group
  4. score_symbol_group
  5. place_symbol_group
  6. move_symbol_group
  7. rotate_symbol_group
"""

import asyncio
import math
import os
from pathlib import Path
import shutil

import pytest
import sexpdata

from kcaa.tools.schematic_group_tools import (
    _GRID_MM,
    _GROUP_PROPERTY,
    _compute_group_union_bbox,
    _compute_proximity_score,
    _find_anchor,
    _get_sym_at,
    _get_sym_property,
    _grid_arrange_relative,
    _iter_symbols,
    _snap_to_grid,
)
from kcaa.utils.schematic_sexp_utils import save_schematic
from kcaa.utils.skip_compat import safe_schematic
from kcaa.utils.symbol_geometry import lib_point_to_world

FIXTURE_SCH = os.path.join(os.path.dirname(__file__), "fixtures", "tools_test.kicad_sch")
_PLACED_REFS = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "C1")
_TEST_GROUP = "test_power"

# Asymmetric body with an off-centre bbox; 180/270 produce a different body
# centre/top than 0/90, unlike the symmetric R_Small fixture.
_ASYMMETRIC_LIB_TEXT = """
(symbol "Asym"
  (property "Reference" "U" (at 0 0 0) (effects (font (size 1.27 1.27))))
  (property "Value" "Asym" (at 0 2.54 0) (effects (font (size 1.27 1.27))))
  (property "MPN" "XYZ-1" (at 5 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
  (symbol "Asym_0_1"
    (rectangle (start -1 2) (end 1 -1)))
  (symbol "Asym_0_2"
    (rectangle (start -4 20) (end 4 -10)))
  (symbol "Asym_1_1"
    (pin passive line (at -3 -0.5 0) (length 2)
      (name "" (effects (font (size 1.27 1.27))))
      (number "1" (effects (font (size 1.27 1.27))))))
)
"""


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


class _MockMCP:
    def __init__(self):
        self.tools: dict = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def _get_tools() -> dict:
    from kcaa.tools.schematic_group_tools import register_schematic_group_tools

    mock = _MockMCP()
    register_schematic_group_tools(mock)
    return mock.tools


def _get_symbol_edit_tools() -> dict:
    from kcaa.tools.symbol_edit_tools import register_symbol_edit_tools

    mock = _MockMCP()
    register_symbol_edit_tools(mock)
    return mock.tools


def _run(coro):
    return asyncio.run(coro)


def _sexp_tag(node: object) -> str | None:
    """Return an s-expression node's head symbol, or None for non-nodes."""
    if not (isinstance(node, list) and node and isinstance(node[0], sexpdata.Symbol)):
        return None
    return node[0].value()


def _sexp_child(node: list, tag: str) -> list | None:
    """Return the first direct child of *node* whose head is *tag*."""
    for child in node[1:]:
        if _sexp_tag(child) == tag:
            return child
    return None


def _r_small_rotated_half_height(rotation: int) -> float:
    """Half-height of R_Small at *rotation*, from fixture rectangle/pin geometry."""
    tree = sexpdata.loads(Path(FIXTURE_SCH).read_text())
    lib_symbols = next(node for node in tree if _sexp_tag(node) == "lib_symbols")
    lib = next(
        node
        for node in lib_symbols[1:]
        if _sexp_tag(node) == "symbol" and len(node) >= 2 and node[1] == "Device:R_Small"
    )
    points: list[tuple[float, float]] = []
    for unit in lib[2:]:
        if _sexp_tag(unit) != "symbol":
            continue
        for primitive in unit[2:]:
            tag = _sexp_tag(primitive)
            if tag == "rectangle":
                start = _sexp_child(primitive, "start")
                end = _sexp_child(primitive, "end")
                points.extend([(float(start[1]), float(start[2])), (float(end[1]), float(end[2]))])
            elif tag == "pin":
                at = _sexp_child(primitive, "at")
                length = _sexp_child(primitive, "length")
                x, y = float(at[1]), float(at[2])
                points.append((x, y))
                if length is not None:
                    radians = math.radians(float(at[3]) if len(at) > 3 else 0.0)
                    points.append(
                        (
                            x + float(length[1]) * math.cos(radians),
                            y + float(length[1]) * math.sin(radians),
                        )
                    )

    def rotate(px: float, py: float) -> tuple[float, float]:
        r = rotation % 360
        if r == 0:
            return px, py
        if r == 90:
            return -py, px
        if r == 180:
            return -px, -py
        if r == 270:
            return py, -px
        raise AssertionError(f"unsupported rotation {rotation}")

    # lib is Y-up; the placed world frame is Y-down.
    world_ys = [-rotate(px, py)[1] for px, py in points]
    return (max(world_ys) - min(world_ys)) / 2.0


def _raw_property_at(raw_node: list, name: str) -> tuple[float, float, int]:
    """Return ``(x, y, rotation)`` from a raw symbol property's ``at``."""
    for child in raw_node:
        if _sexp_tag(child) != "property":
            continue
        atom = child[1]
        text = atom.value() if isinstance(atom, sexpdata.Symbol) else atom
        if text != name:
            continue
        at = _sexp_child(child, "at")
        assert at is not None, f"property {name!r} has no at node"
        rotation = int(float(at[3])) if len(at) > 3 else 0
        return float(at[1]), float(at[2]), rotation
    raise AssertionError(f"property {name!r} not found")


def _symbol_property_at(sym: object, name: str) -> tuple[float, float, int]:
    """Return ``(x, y, rotation)`` from a placed symbol property's ``at``."""
    return _raw_property_at(sym._pv._tree, name)


def _symbol_property_justify(sym: object, name: str) -> list[str]:
    """Return a placed symbol property's justify token texts (empty if none)."""
    for child in sym._pv._tree:
        if _sexp_tag(child) != "property":
            continue
        atom = child[1]
        text = atom.value() if isinstance(atom, sexpdata.Symbol) else atom
        if text != name:
            continue
        effects = _sexp_child(child, "effects")
        justify = _sexp_child(effects, "justify") if effects is not None else None
        if justify is None:
            return []
        return [
            token.value() if isinstance(token, sexpdata.Symbol) else str(token)
            for token in justify[1:]
        ]
    raise AssertionError(f"property {name!r} not found")


def _asym_lib_raw() -> list:
    """Return the asymmetric test library symbol raw node."""
    return sexpdata.loads(_ASYMMETRIC_LIB_TEXT)


def _write_asym_group_schematic(
    path: Path, body_style: int = 1, register_library: bool = True
) -> list:
    """Copy the fixture and add two asymmetric symbols for group rotation."""
    from kcaa.tools.symbol_edit_tools import _add_lib_symbol, _build_placed_symbol

    shutil.copy(FIXTURE_SCH, path)
    sch = safe_schematic(str(path))
    lib_raw = _asym_lib_raw()
    if register_library:
        _add_lib_symbol(sch.lib_symbols, lib_raw, "Test")
    for reference, x, y in (("U1", 50.0, 50.0), ("U2", 70.0, 50.0)):
        sch.new_from_list(
            _build_placed_symbol(
                "Test:Asym",
                x,
                y,
                0,
                1,
                reference,
                "Asym",
                "sch-uuid",
                "proj",
                lib_raw,
                body_style=body_style,
            )
        )
    save_schematic(str(path), sch)
    return lib_raw


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sch_data():
    return safe_schematic(FIXTURE_SCH)


@pytest.fixture(scope="module")
def tools():
    return _get_tools()


@pytest.fixture
def sch_copy(tmp_path):
    dest = tmp_path / "test.kicad_sch"
    shutil.copy(FIXTURE_SCH, dest)
    return str(dest)


@pytest.fixture
def sch_with_group(sch_copy, tools):
    """Fixture that assigns R1,R2,R3,R4 to _TEST_GROUP and returns the path."""
    result = _run(tools["assign_symbols_to_group"](sch_copy, ["R1", "R2", "R3", "R4"], _TEST_GROUP))
    assert "error" not in result, f"assign failed: {result.get('error')}"
    return sch_copy


# ===========================================================================
# Property helpers
# ===========================================================================


class TestPropertyHelpers:
    """Verify symbol property read / write / delete."""

    def test_get_existing_property(self, sch_data):
        for sym in _iter_symbols(sch_data):
            if _get_sym_property(sym, "Reference") == "R1":
                assert _get_sym_property(sym, "Reference") == "R1"
                assert _get_sym_property(sym, "Value") == "R_Small"
                return
        pytest.fail("R1 not found in fixture")

    def test_get_nonexistent_property(self, sch_data):
        for sym in _iter_symbols(sch_data):
            if _get_sym_property(sym, "Reference") == "R1":
                assert _get_sym_property(sym, "nonexistent_prop") is None
                return
        pytest.fail("R1 not found in fixture")

    def test_set_and_delete_property(self, sch_copy, tools):
        # Set via MCP tool, then verify persistence through reload
        result = _run(tools["assign_symbols_to_group"](sch_copy, ["R1"], "temp_group"))
        assert "error" not in result
        assert result["assigned"] == ["R1"]

        # Reload and verify
        sch = safe_schematic(sch_copy)
        found = False
        for sym in _iter_symbols(sch):
            if _get_sym_property(sym, "Reference") == "R1":
                assert _get_sym_property(sym, _GROUP_PROPERTY) == "temp_group"
                found = True
        assert found, "R1 not found after reload"

        # Remove via unassign (empty group name)
        result2 = _run(tools["assign_symbols_to_group"](sch_copy, ["R1"], ""))
        assert "error" not in result2
        assert result2["group_name"] == "(unassigned)"

        # Reload and verify removal
        sch2 = safe_schematic(sch_copy)
        for sym in _iter_symbols(sch2):
            if _get_sym_property(sym, "Reference") == "R1":
                assert _get_sym_property(sym, _GROUP_PROPERTY) is None
                return
        pytest.fail("R1 not found")


# ===========================================================================
# Symbol info helpers
# ===========================================================================


class TestSymbolInfo:
    """Verify _get_sym_at and _get_sym_pin_count."""

    def test_get_sym_at_returns_expected_position(self, sch_data):
        """R1 is at (161.29, 105.41, 0)."""
        for sym in _iter_symbols(sch_data):
            if _get_sym_property(sym, "Reference") == "R1":
                x, y, rot = _get_sym_at(sym)
                assert x == pytest.approx(161.29, abs=0.1)
                assert y == pytest.approx(105.41, abs=0.1)
                assert rot == 0.0
                return
        pytest.fail("R1 not found")

    def test_r2_position(self, sch_data):
        """R2 is at (100.0, 100.0)."""
        for sym in _iter_symbols(sch_data):
            if _get_sym_property(sym, "Reference") == "R2":
                x, y, rot = _get_sym_at(sym)
                assert x == pytest.approx(100.0, abs=0.1)
                assert y == pytest.approx(100.0, abs=0.1)
                return
        pytest.fail("R2 not found")

    def test_all_placed_symbols_have_ref_and_position(self, sch_data):
        refs_found = set()
        for sym in _iter_symbols(sch_data):
            ref = _get_sym_property(sym, "Reference")
            if ref and ref in _PLACED_REFS:
                x, y, _ = _get_sym_at(sym)
                assert isinstance(x, float)
                assert isinstance(y, float)
                refs_found.add(ref)
        assert refs_found == set(_PLACED_REFS), f"Expected all 8 refs, found: {sorted(refs_found)}"


# ===========================================================================
# Grid and snapping
# ===========================================================================


class TestSnapToGrid:
    def test_snap_exact_on_grid(self):
        assert _snap_to_grid(5.08) == 5.08
        assert _snap_to_grid(0.0) == 0.0

    def test_snap_off_grid(self):
        assert _snap_to_grid(5.0) == pytest.approx(5.08, abs=0.01)
        assert _snap_to_grid(3.0) == pytest.approx(2.54, abs=0.01)

    def test_negative_values(self):
        assert _snap_to_grid(-5.0) == pytest.approx(-5.08, abs=0.01)

    def test_snap_is_multiple_of_grid(self):
        for val in (1.0, 2.5, 7.3, -3.6, 100.0):
            snapped = _snap_to_grid(val)
            remainder = abs(snapped / _GRID_MM - round(snapped / _GRID_MM))
            assert remainder < 1e-6, f"{snapped} not on grid"


# ===========================================================================
# Group member helpers
# ===========================================================================


class TestFindAnchor:
    def test_highest_pin_count_wins(self):
        members = [
            {"reference": "U1", "pin_count": 8},
            {"reference": "R1", "pin_count": 2},
            {"reference": "C1", "pin_count": 2},
        ]
        anchor = _find_anchor(members)
        assert anchor["reference"] == "U1"

    def test_tie_broken_by_reference_sort(self):
        members = [
            {"reference": "R2", "pin_count": 2},
            {"reference": "R1", "pin_count": 2},
        ]
        anchor = _find_anchor(members)
        # max() on (pin_count, reference) → R2 wins (alphabetically larger)
        assert anchor["reference"] == "R2"

    def test_empty_returns_none(self):
        assert _find_anchor([]) is None


class TestComputeGroupUnionBbox:
    def test_union_bbox_from_members(self):
        members = [
            {"reference": "A", "body_bbox": {"min_x": 0, "min_y": 0, "max_x": 10, "max_y": 10}},
            {"reference": "B", "body_bbox": {"min_x": 5, "min_y": 5, "max_x": 20, "max_y": 15}},
        ]
        bbox = _compute_group_union_bbox(members)
        assert bbox["min_x"] == 0
        assert bbox["min_y"] == 0
        assert bbox["max_x"] == 20
        assert bbox["max_y"] == 15

    def test_union_bbox_with_relative_layout(self):
        members = [
            {"reference": "A", "body_bbox": {"min_x": 0, "min_y": 0, "max_x": 10, "max_y": 10}},
            {"reference": "B", "body_bbox": {"min_x": 0, "min_y": 0, "max_x": 5, "max_y": 5}},
        ]
        layout = [
            {"reference": "A", "dx": 0, "dy": 0},
            {"reference": "B", "dx": 10, "dy": 0},
        ]
        bbox = _compute_group_union_bbox(members, layout)
        assert bbox["min_x"] == 0
        assert bbox["max_x"] == 15
        assert bbox["min_y"] == 0
        assert bbox["max_y"] == 10

    def test_no_bbox_data_returns_none(self):
        members = [{"reference": "X"}]
        assert _compute_group_union_bbox(members) is None


# ===========================================================================
# Grid layout
# ===========================================================================


class TestGridArrangeRelative:
    def test_returns_all_non_anchor_members(self):
        anchor = {
            "reference": "U1",
            "x": 100,
            "y": 100,
            "body_bbox": {"min_x": 95, "min_y": 95, "max_x": 105, "max_y": 105},
            "pin_count": 8,
        }
        non_anchor = [
            {
                "reference": "R1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -2, "min_y": -1, "max_x": 2, "max_y": 1},
            },
            {
                "reference": "C1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -3, "min_y": -4, "max_x": 3, "max_y": 4},
            },
        ]
        result = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        refs = {r["reference"] for r in result}
        assert refs == {"R1", "C1"}

    def test_anchor_bbox_offset_is_relative(self):
        anchor = {
            "reference": "U1",
            "x": 100,
            "y": 100,
            "body_bbox": {"min_x": 95, "min_y": 95, "max_x": 105, "max_y": 105},
            "pin_count": 8,
        }
        non_anchor = [
            {
                "reference": "R1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -2, "min_y": -1, "max_x": 2, "max_y": 1},
            },
        ]
        result = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        r = result[0]
        assert r["reference"] == "R1"
        assert r["dx"] > 0
        assert abs(r["dx"] / _GRID_MM - round(r["dx"] / _GRID_MM)) < 1e-6

    def test_fallback_without_bbox(self):
        anchor = {"reference": "U1", "x": 100, "y": 100, "pin_count": 8}
        non_anchor = [
            {"reference": "R1", "pin_count": 2},
            {"reference": "C1", "pin_count": 2},
        ]
        result = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        assert len(result) == 2
        for r in result:
            assert "fallback grid" in r["rationale"]

    def test_members_sorted_by_pin_count_descending(self):
        anchor = {
            "reference": "U1",
            "x": 100,
            "y": 100,
            "body_bbox": {"min_x": 95, "min_y": 95, "max_x": 105, "max_y": 105},
            "pin_count": 10,
        }
        non_anchor = [
            {
                "reference": "R1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -2, "min_y": -1, "max_x": 2, "max_y": 1},
            },
            {
                "reference": "U2",
                "x": 0,
                "y": 0,
                "pin_count": 6,
                "body_bbox": {"min_x": -5, "min_y": -5, "max_x": 5, "max_y": 5},
            },
        ]
        result = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        assert result[0]["reference"] == "U2"

    def test_result_is_deterministic(self):
        anchor = {
            "reference": "U1",
            "x": 100,
            "y": 100,
            "body_bbox": {"min_x": 95, "min_y": 95, "max_x": 105, "max_y": 105},
            "pin_count": 8,
        }
        non_anchor = [
            {
                "reference": "R1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -2, "min_y": -1, "max_x": 2, "max_y": 1},
            },
            {
                "reference": "C1",
                "x": 0,
                "y": 0,
                "pin_count": 2,
                "body_bbox": {"min_x": -3, "min_y": -4, "max_x": 3, "max_y": 4},
            },
        ]
        r1 = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        r2 = _grid_arrange_relative(anchor, non_anchor, gap_mm=2.54)
        assert r1 == r2


# ===========================================================================
# Proximity scoring
# ===========================================================================


class TestComputeProximityScore:
    def test_single_member_returns_zero(self):
        members = [{"reference": "R1", "x": 100, "y": 100}]
        score = _compute_proximity_score(members)
        assert score["mean_nn_mm"] == 0.0
        assert score["mean_spread_mm"] == 0.0

    def test_two_members_same_position(self):
        members = [
            {"reference": "R1", "x": 100, "y": 100},
            {"reference": "R2", "x": 100, "y": 100},
        ]
        score = _compute_proximity_score(members)
        assert score["mean_nn_mm"] == 0.0
        assert score["mean_spread_mm"] == 0.0

    def test_positive_distance_gives_positive_score(self):
        members = [
            {"reference": "R1", "x": 0, "y": 0},
            {"reference": "R2", "x": 10, "y": 0},
            {"reference": "R3", "x": 0, "y": 10},
        ]
        score = _compute_proximity_score(members)
        assert score["mean_nn_mm"] > 0.0
        assert score["mean_spread_mm"] > 0.0

    def test_compact_group_has_lower_score_than_spread(self):
        compact = [
            {"reference": "A", "x": 100, "y": 100},
            {"reference": "B", "x": 105, "y": 100},
            {"reference": "C", "x": 100, "y": 105},
        ]
        spread = [
            {"reference": "A", "x": 100, "y": 100},
            {"reference": "B", "x": 200, "y": 100},
            {"reference": "C", "x": 100, "y": 200},
        ]
        score_compact = _compute_proximity_score(compact)
        score_spread = _compute_proximity_score(spread)
        assert score_compact["mean_spread_mm"] < score_spread["mean_spread_mm"]


# ===========================================================================
# MCP tool: assign_symbols_to_group
# ===========================================================================


class TestAssignSymbolsToGroup:
    def test_assigns_symbols_and_returns_expected_fields(self, tools, sch_copy):
        result = _run(tools["assign_symbols_to_group"](sch_copy, ["R1", "R2", "R3"], _TEST_GROUP))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_name"] == _TEST_GROUP
        assert sorted(result["assigned"]) == ["R1", "R2", "R3"]
        assert result["not_found"] == []
        assert os.path.exists(result["backup_path"])

    def test_reports_not_found(self, tools, sch_copy):
        result = _run(
            tools["assign_symbols_to_group"](sch_copy, ["R1", "NONEXISTENT"], _TEST_GROUP)
        )
        assert "error" not in result
        assert result["assigned"] == ["R1"]
        assert result["not_found"] == ["NONEXISTENT"]

    def test_all_not_found_returns_error(self, tools, sch_copy):
        result = _run(tools["assign_symbols_to_group"](sch_copy, ["XXX", "YYY"], _TEST_GROUP))
        assert "error" in result
        assert result["not_found"] == ["XXX", "YYY"]

    def test_remove_from_group_with_empty_name(self, tools, sch_with_group):
        result = _run(tools["assign_symbols_to_group"](sch_with_group, ["R1"], ""))
        assert "error" not in result
        assert result["group_name"] == "(unassigned)"
        assert result["assigned"] == ["R1"]

    def test_reassign_to_different_group(self, tools, sch_with_group):
        result = _run(tools["assign_symbols_to_group"](sch_with_group, ["R1", "R2"], "other_group"))
        assert "error" not in result
        assert result["group_name"] == "other_group"
        assert sorted(result["assigned"]) == ["R1", "R2"]

    def test_rejects_non_sch_file(self, tools):
        result = _run(tools["assign_symbols_to_group"]("/tmp/test.txt", ["R1"], _TEST_GROUP))
        assert "error" in result
        assert ".kicad_sch" in result["error"]


# ===========================================================================
# MCP tool: list_symbol_groups
# ===========================================================================


class TestListSymbolGroups:
    def test_empty_no_groups(self, tools, sch_copy):
        result = _run(tools["list_symbol_groups"](sch_copy))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_count"] == 0
        assert result["ungrouped_count"] == len(_PLACED_REFS)
        assert result["groups"] == []

    def test_lists_groups_after_assign(self, tools, sch_with_group):
        result = _run(tools["list_symbol_groups"](sch_with_group))
        assert "error" not in result
        assert result["group_count"] == 1
        groups = result["groups"]
        assert groups[0]["group_name"] == _TEST_GROUP
        assert groups[0]["member_count"] == 4
        assert sorted(groups[0]["members"]) == ["R1", "R2", "R3", "R4"]
        assert groups[0]["anchor_ref"] in ("R1", "R2", "R3", "R4")
        bbox = groups[0]["bbox"]
        assert bbox["min_x"] <= bbox["max_x"]
        assert bbox["min_y"] <= bbox["max_y"]
        assert result["ungrouped_count"] == 4

    def test_multiple_groups(self, tools, sch_copy):
        _run(tools["assign_symbols_to_group"](sch_copy, ["R1", "R2"], "group_a"))
        _run(tools["assign_symbols_to_group"](sch_copy, ["R3", "R4"], "group_b"))
        result = _run(tools["list_symbol_groups"](sch_copy))
        assert result["group_count"] == 2
        group_names = {g["group_name"] for g in result["groups"]}
        assert group_names == {"group_a", "group_b"}
        assert result["ungrouped_count"] == 4


# ===========================================================================
# MCP tool: get_symbol_group
# ===========================================================================


class TestGetSymbolGroup:
    def test_returns_member_details(self, tools, sch_with_group):
        result = _run(tools["get_symbol_group"](sch_with_group, _TEST_GROUP))
        assert "error" not in result
        assert result["group_name"] == _TEST_GROUP
        assert result["member_count"] == 4
        member_refs = {m["reference"] for m in result["members"]}
        assert member_refs == {"R1", "R2", "R3", "R4"}
        for m in result["members"]:
            assert "x" in m
            assert "y" in m
            assert "rotation" in m
            assert "pin_count" in m
            assert m["pin_count"] >= 0  # skip library may return 0 for schematic symbol pins
        assert result["anchor_ref"] is not None
        assert result["anchor_ref"] in ("R1", "R2", "R3", "R4")
        bbox = result["bbox"]
        assert bbox["min_x"] <= bbox["max_x"]

    def test_unknown_group_returns_error(self, tools, sch_copy):
        result = _run(tools["get_symbol_group"](sch_copy, "nonexistent"))
        assert "error" in result
        assert "nonexistent" in result["error"]


# ===========================================================================
# MCP tool: score_symbol_group
# ===========================================================================


class TestScoreSymbolGroup:
    def test_returns_proximity_metrics(self, tools, sch_with_group):
        result = _run(tools["score_symbol_group"](sch_with_group, _TEST_GROUP))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_name"] == _TEST_GROUP
        assert result["member_count"] == 4
        assert result["anchor_ref"] in ("R1", "R2", "R3", "R4")
        assert isinstance(result["mean_nn_mm"], int | float)
        assert isinstance(result["mean_spread_mm"], int | float)
        assert math.isfinite(result["mean_nn_mm"])
        assert math.isfinite(result["mean_spread_mm"])
        assert result["mean_spread_mm"] >= 0

    def test_unknown_group_returns_error(self, tools, sch_copy):
        result = _run(tools["score_symbol_group"](sch_copy, "nonexistent"))
        assert "error" in result


# ===========================================================================
# MCP tool: place_symbol_group
# ===========================================================================


class TestPlaceSymbolGroup:
    def test_places_all_members(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_name"] == _TEST_GROUP
        assert result["placed_count"] == 4
        # Empty sheet: should find clear position
        assert result["found_clear_position"] is True
        placed_refs = {p["reference"] for p in result["placed"]}
        assert placed_refs == {"R1", "R2", "R3", "R4"}
        assert result["anchor_ref"] in ("R1", "R2", "R3", "R4")

    def test_placed_positions_are_on_grid(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        assert "error" not in result
        for p in result["placed"]:
            assert abs(p["x"] / _GRID_MM - round(p["x"] / _GRID_MM)) < 1e-6, (
                f"{p['reference']} x={p['x']} not on grid"
            )
            assert abs(p["y"] / _GRID_MM - round(p["y"] / _GRID_MM)) < 1e-6, (
                f"{p['reference']} y={p['y']} not on grid"
            )

    def test_anchor_preserves_rotation(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        anchor_placed = next(p for p in result["placed"] if p["reference"] == result["anchor_ref"])
        assert "rotation" in anchor_placed

    def test_returns_proximity_scores(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        assert "mean_nn_mm" in result
        assert "mean_spread_mm" in result
        assert math.isfinite(result["mean_nn_mm"])

    def test_backup_created(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        backup = result.get("backup_path")
        assert backup is not None
        assert os.path.exists(backup)

    def test_empty_group_returns_error(self, tools, sch_copy):
        result = _run(tools["place_symbol_group"](sch_copy, "nonexistent_group"))
        assert "error" in result

    def test_custom_gap_is_accepted(self, tools, sch_with_group):
        result = _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP, gap_mm=5.0))
        assert "error" not in result
        assert result["placed_count"] == 4

    def test_fields_move_when_lib_cache_is_missing(self, tools, tmp_path):
        """Missing lib cache still follows the member (same fallback as move/rotate)."""
        path = tmp_path / "place_missing_lib.kicad_sch"
        _write_asym_group_schematic(path, register_library=False)

        before = safe_schematic(str(path))
        old_u1 = {
            name: _symbol_property_at(
                next(
                    sym
                    for sym in _iter_symbols(before)
                    if _get_sym_property(sym, "Reference") == "U1"
                ),
                name,
            )
            for name in ("Reference", "Value", "MPN")
        }

        assigned = _run(tools["assign_symbols_to_group"](str(path), ["U1", "U2"], "no_lib"))
        assert "error" not in assigned, assigned
        result = _run(tools["place_symbol_group"](str(path), "no_lib"))
        assert "error" not in result, result

        sch = safe_schematic(str(path))
        moved = next(
            sym for sym in _iter_symbols(sch) if _get_sym_property(sym, "Reference") == "U1"
        )
        anchor_x, anchor_y, rotation = _get_sym_at(moved)
        assert _symbol_property_at(moved, "Reference")[:2] == pytest.approx(
            (anchor_x, anchor_y - 2.6), abs=1e-6
        )
        assert _symbol_property_at(moved, "Value")[:2] == pytest.approx(
            (anchor_x, anchor_y - 0.2), abs=1e-6
        )
        assert _symbol_property_at(moved, "MPN")[:2] == pytest.approx(
            lib_point_to_world(5.0, 0.0, anchor_x, anchor_y, int(rotation)), abs=1e-6
        )
        for name, old_value in old_u1.items():
            assert _symbol_property_at(moved, name)[:2] != pytest.approx(old_value[:2], abs=1e-6), (
                name
            )

    def test_fields_move_with_members_through_placement(self, tools, tmp_path):
        """place_symbol_group must carry fields to the final anchors/rotations."""
        from kcaa.tools.symbol_edit_tools import _build_placed_symbol
        from kcaa.utils.symbol_geometry import compute_unit_bboxes, lib_bbox_to_world

        path = tmp_path / "place_fields.kicad_sch"
        lib_raw = _write_asym_group_schematic(path)

        before = safe_schematic(str(path))
        old_fields: dict[str, dict[str, tuple[float, float, int]]] = {}
        for sym in _iter_symbols(before):
            ref = _get_sym_property(sym, "Reference")
            if ref not in ("U1", "U2"):
                continue
            old_fields[ref] = {
                name: _symbol_property_at(sym, name) for name in ("Reference", "Value", "MPN")
            }

        assigned = _run(tools["assign_symbols_to_group"](str(path), ["U1", "U2"], "place_fields"))
        assert "error" not in assigned, assigned
        result = _run(tools["place_symbol_group"](str(path), "place_fields"))
        assert "error" not in result, result

        placed_u1 = next(p for p in result["placed"] if p["reference"] == "U1")
        # Layout report value; the persisted angle is asserted from disk below.
        assert placed_u1["rotation"] == 90  # wide body autorotates

        sch = safe_schematic(str(path))
        u1_sym = next(
            sym for sym in _iter_symbols(sch) if _get_sym_property(sym, "Reference") == "U1"
        )
        assert _get_sym_at(u1_sym)[2] == 90
        lib_bbox = compute_unit_bboxes(lib_raw)[1]
        for sym in _iter_symbols(sch):
            ref = _get_sym_property(sym, "Reference")
            if ref not in ("U1", "U2"):
                continue
            anchor_x, anchor_y, rotation = _get_sym_at(sym)
            world = lib_bbox_to_world(lib_bbox, anchor_x, anchor_y, int(rotation))
            expected_ref = (
                (world.min_x + world.max_x) / 2.0,
                world.min_y - 2.6,
            )
            expected_val = (expected_ref[0], expected_ref[1] + 2.4)
            assert _symbol_property_at(sym, "Reference")[:2] == pytest.approx(
                expected_ref, abs=1e-6
            ), ref
            assert _symbol_property_at(sym, "Value")[:2] == pytest.approx(expected_val, abs=1e-6), (
                ref
            )

            mpn = _symbol_property_at(sym, "MPN")
            expected_mpn = lib_point_to_world(5.0, 0.0, anchor_x, anchor_y, int(rotation))
            assert mpn[:2] == pytest.approx(expected_mpn, abs=1e-6), ref

            direct = _build_placed_symbol(
                "Test:Asym",
                anchor_x,
                anchor_y,
                int(rotation),
                1,
                ref,
                "Asym",
                "sch-uuid",
                "proj",
                lib_raw,
            )
            direct_mpn = _raw_property_at(direct, "MPN")
            assert mpn[0] - anchor_x == pytest.approx(direct_mpn[0] - anchor_x, abs=1e-6)
            assert mpn[1] - anchor_y == pytest.approx(direct_mpn[1] - anchor_y, abs=1e-6)

        # The autorotated member's fields must have left their pre-place spots.
        moved = next(
            sym for sym in _iter_symbols(sch) if _get_sym_property(sym, "Reference") == "U1"
        )
        for name, old_value in old_fields["U1"].items():
            new_value = _symbol_property_at(moved, name)
            assert new_value[:2] != pytest.approx(old_value[:2], abs=1e-6), name


# ===========================================================================
# MCP tool: move_symbol_group
# ===========================================================================


class TestMoveSymbolGroup:
    def test_moves_all_members_to_new_position(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        target_x, target_y = 50.0, 50.0
        result = _run(tools["move_symbol_group"](sch_with_group, _TEST_GROUP, target_x, target_y))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_name"] == _TEST_GROUP
        assert result["moved_count"] == 4
        assert result["anchor_position"]["x"] == pytest.approx(target_x, abs=_GRID_MM)
        assert result["anchor_position"]["y"] == pytest.approx(target_y, abs=_GRID_MM)

    def test_backup_created(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["move_symbol_group"](sch_with_group, _TEST_GROUP, 80.0, 80.0))
        backup = result.get("backup_path")
        assert backup is not None
        assert os.path.exists(backup)

    def test_fields_translate_with_members(self, tools, tmp_path):
        """move_symbol_group translates every field with its member."""
        path = tmp_path / "move_fields.kicad_sch"
        _write_asym_group_schematic(path)

        assigned = _run(tools["assign_symbols_to_group"](str(path), ["U1", "U2"], "move_fields"))
        assert "error" not in assigned, assigned

        before = safe_schematic(str(path))
        old: dict[str, tuple[tuple[float, float, float], dict[str, tuple[float, float, int]]]] = {}
        for sym in _iter_symbols(before):
            ref = _get_sym_property(sym, "Reference")
            if ref not in ("U1", "U2"):
                continue
            old[ref] = (
                _get_sym_at(sym),
                {name: _symbol_property_at(sym, name) for name in ("Reference", "Value", "MPN")},
            )
        # The MPN sits 5 mm to the right of each member's anchor.
        for anchor, fields in old.values():
            assert fields["MPN"][0] - anchor[0] == pytest.approx(5.0, abs=1e-6)

        result = _run(tools["move_symbol_group"](str(path), "move_fields", 30.0, 30.0))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"

        sch = safe_schematic(str(path))
        for sym in _iter_symbols(sch):
            ref = _get_sym_property(sym, "Reference")
            if ref not in ("U1", "U2"):
                continue
            old_at, old_fields = old[ref]
            anchor_x, anchor_y, rotation = _get_sym_at(sym)
            assert rotation == old_at[2], ref
            assert (anchor_x, anchor_y) != pytest.approx(old_at[:2], abs=1e-6), ref
            for name, old_value in old_fields.items():
                expected = (
                    anchor_x + (old_value[0] - old_at[0]),
                    anchor_y + (old_value[1] - old_at[1]),
                )
                actual = _symbol_property_at(sym, name)
                assert actual[:2] == pytest.approx(expected, abs=1e-6), (ref, name)
                assert actual[:2] != pytest.approx(old_value[:2], abs=1e-6), (ref, name)

    def test_empty_group_returns_error(self, tools, sch_copy):
        result = _run(tools["move_symbol_group"](sch_copy, "nonexistent", 50.0, 50.0))
        assert "error" in result


# ===========================================================================
# MCP tool: rotate_symbol_group
# ===========================================================================


class TestRotateSymbolGroup:
    def test_rotates_all_members(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["rotate_symbol_group"](sch_with_group, _TEST_GROUP, 90.0))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"
        assert result["group_name"] == _TEST_GROUP
        assert result["rotated_count"] == 4
        assert result["rotation_delta"] == 90.0

    def test_rotated_members_reposition_reference_and_value(self, tools, sch_with_group):
        """Every rotated member gets horizontal Reference/Value above its body."""
        from kcaa.tools.symbol_edit_tools import FIELD_GAP

        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["rotate_symbol_group"](sch_with_group, _TEST_GROUP, 90.0))
        assert "error" not in result, f"Unexpected error: {result.get('error')}"

        sch = safe_schematic(sch_with_group)
        members = [
            sym
            for sym in _iter_symbols(sch)
            if _get_sym_property(sym, "Reference") in ("R1", "R2", "R3", "R4")
        ]
        assert len(members) == 4
        half_height = _r_small_rotated_half_height(90)

        for sym in members:
            ref = _get_sym_property(sym, "Reference")
            anchor_x, anchor_y, rotation = _get_sym_at(sym)
            assert rotation == 90.0, ref
            ref_x, ref_y, ref_rot = _symbol_property_at(sym, "Reference")
            val_x, val_y, val_rot = _symbol_property_at(sym, "Value")
            assert ref_x == pytest.approx(anchor_x, abs=1e-6), ref
            assert val_x == pytest.approx(anchor_x, abs=1e-6), ref
            assert ref_y == pytest.approx(anchor_y - half_height - FIELD_GAP, abs=1e-6), ref
            assert val_y == pytest.approx(ref_y + 2.4, abs=1e-6), ref
            assert ref_rot == 0, ref
            assert val_rot == 0, ref
            assert _symbol_property_justify(sym, "Reference") == [], ref
            assert _symbol_property_justify(sym, "Value") == [], ref

    def test_marked_field_rotates_with_group(self, tools, tmp_path):
        """A pinned Value keeps its rotated offset through group rotation.

        ``rotate_symbol_group`` delegates field geometry to
        ``_reposition_symbol_fields``: an unmarked Reference/Value is
        re-derived from the new body bbox, while a field that
        ``set_symbol_text`` marked ``(do_not_autoplace yes)`` is rotated with
        the symbol instead.
        """
        path = tmp_path / "group_marked_field.kicad_sch"
        _write_asym_group_schematic(path)
        assigned = _run(tools["assign_symbols_to_group"](str(path), ["U1", "U2"], "marked_fields"))
        assert "error" not in assigned, assigned

        # Move the group to a clear part of the sheet first; its rigid-body
        # rotation check uses the union bbox and would reject the fixture
        # positions, which sit under the R symbols.
        moved_clear = _run(tools["move_symbol_group"](str(path), "marked_fields", 30.0, 150.0))
        assert "error" not in moved_clear, moved_clear

        edit_tools = _get_symbol_edit_tools()
        marked = _run(
            edit_tools["set_symbol_text"](
                schematic_path=str(path),
                items=[
                    {
                        "reference": "U1",
                        "property_name": "Value",
                        "relative_x": 5.08,
                        "relative_y": -2.54,
                    }
                ],
            )
        )
        assert marked.get("success") is True, marked

        before = safe_schematic(str(path))
        u1 = next(
            sym for sym in _iter_symbols(before) if _get_sym_property(sym, "Reference") == "U1"
        )
        # U1 sits at (10.16, 149.86), so the pinned Value lands at (15.24, 147.32).
        assert _get_sym_at(u1) == pytest.approx((10.16, 149.86, 0.0), abs=1e-6)
        assert _symbol_property_at(u1, "Value")[:2] == pytest.approx((15.24, 147.32), abs=1e-6)
        value_node = next(
            child
            for child in u1._pv._tree
            if _sexp_tag(child) == "property" and child[1] == "Value"
        )
        assert _sexp_child(value_node, "do_not_autoplace")[1].value() == "yes"

        rotated = _run(tools["rotate_symbol_group"](str(path), "marked_fields", 90.0))
        assert "error" not in rotated, rotated

        after = safe_schematic(str(path))
        u1 = next(
            sym for sym in _iter_symbols(after) if _get_sym_property(sym, "Reference") == "U1"
        )
        # U2 stays the anchor (pin-count tie broken by reference sort); 90°
        # CCW puts U1 at (30.48, 170.18).  The pinned offset (5.08, -2.54)
        # rotates to (-2.54, -5.08): (27.94, 165.1).
        assert _get_sym_at(u1) == pytest.approx((30.48, 170.18, 90.0), abs=1e-6)
        assert _symbol_property_at(u1, "Value") == pytest.approx((27.94, 165.1, 0), abs=1e-6)

        moved = _run(tools["move_symbol_group"](str(path), "marked_fields", 30.0, 30.0))
        assert "error" not in moved, moved

        after_move = safe_schematic(str(path))
        u1 = next(
            sym for sym in _iter_symbols(after_move) if _get_sym_property(sym, "Reference") == "U1"
        )
        # The anchor snaps to (30.48, 50.8); pure translation keeps the
        # rotated (-2.54, -5.08) offset -> (27.94, 45.72).
        assert _get_sym_at(u1) == pytest.approx((30.48, 50.8, 90.0), abs=1e-6)
        assert _symbol_property_at(u1, "Value") == pytest.approx((27.94, 45.72, 0), abs=1e-6)

    @pytest.mark.parametrize("body_style", [1, 2])
    @pytest.mark.parametrize("rotation", [0, 90, 180, 270])
    def test_rotated_asymmetric_members_reposition_fields(
        self, tools, tmp_path, rotation, body_style
    ):
        """Group field placement matches a fresh placement at each rotation/style."""
        from kcaa.tools.symbol_edit_tools import (
            _build_placed_symbol,
            _place_symbol_fields,
            _raw_placement_unit_style,
        )

        path = tmp_path / "asym_group.kicad_sch"
        lib_raw = _write_asym_group_schematic(path, body_style=body_style)

        assigned = _run(tools["assign_symbols_to_group"](str(path), ["U1", "U2"], "asym_group"))
        assert "error" not in assigned, assigned
        placed = _run(tools["place_symbol_group"](str(path), "asym_group"))
        assert "error" not in placed, placed

        before = safe_schematic(str(path))
        before_rotations: dict[str, float] = {}
        for sym in _iter_symbols(before):
            ref = _get_sym_property(sym, "Reference")
            if ref not in ("U1", "U2"):
                continue
            anchor_x, anchor_y, member_rotation = _get_sym_at(sym)
            unit_no, body_style = _raw_placement_unit_style(sym._pv._tree)
            _place_symbol_fields(
                sym._pv._tree,
                lib_raw,
                int(member_rotation),
                (anchor_x, anchor_y),
                unit_no,
                None,
                body_style,
            )
            mpn_x, mpn_y = lib_point_to_world(5.0, 0.0, anchor_x, anchor_y, int(member_rotation))
            for child in sym._pv._tree:
                if _sexp_tag(child) != "property":
                    continue
                atom = child[1]
                if (atom.value() if isinstance(atom, sexpdata.Symbol) else atom) != "MPN":
                    continue
                at = _sexp_child(child, "at")
                at[1], at[2] = mpn_x, mpn_y
                break
            before_rotations[ref] = member_rotation
        save_schematic(str(path), before)

        result = _run(tools["rotate_symbol_group"](str(path), "asym_group", float(rotation)))
        assert "error" not in result, result

        sch = safe_schematic(str(path))
        members = [
            sym for sym in _iter_symbols(sch) if _get_sym_property(sym, "Reference") in ("U1", "U2")
        ]
        assert len(members) == 2

        for sym in members:
            ref = _get_sym_property(sym, "Reference")
            anchor_x, anchor_y, actual_rotation = _get_sym_at(sym)
            assert actual_rotation == (before_rotations[ref] + rotation) % 360, ref
            direct = _build_placed_symbol(
                "Test:Asym",
                anchor_x,
                anchor_y,
                int(actual_rotation),
                1,
                ref,
                "Asym",
                "sch-uuid",
                "proj",
                lib_raw,
                body_style=body_style,
            )
            for name in ("Reference", "Value", "MPN"):
                expected = _raw_property_at(direct, name)
                actual = _symbol_property_at(sym, name)
                assert actual[0] == pytest.approx(expected[0], abs=1e-6), (ref, name)
                assert actual[1] == pytest.approx(expected[1], abs=1e-6), (ref, name)

    def test_zero_rotation_is_noop(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["rotate_symbol_group"](sch_with_group, _TEST_GROUP, 0.0))
        assert "error" not in result
        assert result["rotation_delta"] == 0.0

    def test_negative_angle_is_accepted(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["rotate_symbol_group"](sch_with_group, _TEST_GROUP, -45.0))
        assert "error" not in result
        assert result["rotation_delta"] == -45.0

    def test_backup_created(self, tools, sch_with_group):
        _run(tools["place_symbol_group"](sch_with_group, _TEST_GROUP))
        result = _run(tools["rotate_symbol_group"](sch_with_group, _TEST_GROUP, 180.0))
        backup = result.get("backup_path")
        assert backup is not None
        assert os.path.exists(backup)

    def test_empty_group_returns_error(self, tools, sch_copy):
        result = _run(tools["rotate_symbol_group"](sch_copy, "nonexistent", 90.0))
        assert "error" in result


# ===========================================================================
# Round-trip: assign -> place -> move -> verify
# ===========================================================================


class TestRoundTrip:
    """End-to-end: assign, place, move, re-read, and verify persistence."""

    def test_full_workflow(self, tools, sch_copy):
        # 1. Assign
        r1 = _run(tools["assign_symbols_to_group"](sch_copy, ["R5", "R6", "R7"], "rt_group"))
        assert "error" not in r1

        # 2. List
        r2 = _run(tools["list_symbol_groups"](sch_copy))
        assert r2["group_count"] == 1
        assert r2["groups"][0]["group_name"] == "rt_group"

        # 3. Get
        r3 = _run(tools["get_symbol_group"](sch_copy, "rt_group"))
        member_refs = {m["reference"] for m in r3["members"]}
        assert member_refs == {"R5", "R6", "R7"}

        # 4. Place
        r4 = _run(tools["place_symbol_group"](sch_copy, "rt_group"))
        assert r4["placed_count"] == 3

        # 5. Move
        r5 = _run(tools["move_symbol_group"](sch_copy, "rt_group", 50.0, 60.0))
        assert r5["moved_count"] == 3

        # 6. Re-read
        r6 = _run(tools["get_symbol_group"](sch_copy, "rt_group"))
        for m in r6["members"]:
            assert abs(m["x"] - 50.0) < 100.0
            assert abs(m["y"] - 60.0) < 100.0
