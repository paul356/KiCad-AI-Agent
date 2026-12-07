"""Tests for junction deletion and orphan pruning (issue #354).

Every fixture is a real ``.kicad_sch`` file written by this module: a
minimal schematic with an embedded resistor symbol, an embedded power
symbol, and the wire/junction/label/sheet geometry each test needs.  No
tool logic is mocked.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import uuid

import pytest

_ROOT_UUID = "11111111-1111-1111-1111-111111111111"

# R_Small pins sit 2.54 mm above/below the placement anchor; GND's single
# hidden power pin sits at its anchor.
_LIB_SYMBOLS = """    (symbol "Device:R_Small" (pin_numbers (hide yes)) (pin_names (offset 0.254) (hide yes))
      (exclude_from_sim no) (in_bom yes) (on_board yes)
      (property "Reference" "R" (at 0 0 90) (effects (font (size 1.27 1.27))))
      (property "Value" "R_Small" (at 1.778 0 90) (effects (font (size 1.27 1.27))))
      (property "Footprint" "" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
      (property "Datasheet" "" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
      (symbol "R_Small_0_1"
        (rectangle (start -0.762 1.778) (end 0.762 -1.778)
          (stroke (width 0.2032) (type default)) (fill (type none))))
      (symbol "R_Small_1_1"
        (pin passive line (at 0 2.54 270) (length 0.762)
          (name "" (effects (font (size 1.27 1.27))))
          (number "1" (effects (font (size 1.27 1.27)))))
        (pin passive line (at 0 -2.54 90) (length 0.762)
          (name "" (effects (font (size 1.27 1.27))))
          (number "2" (effects (font (size 1.27 1.27)))))))
    (symbol "power:GND" (power) (pin_numbers (hide yes)) (pin_names (offset 0) (hide yes))
      (exclude_from_sim no) (in_bom yes) (on_board yes)
      (property "Reference" "#PWR?" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
      (property "Value" "GND" (at 0 -3.81 0) (effects (font (size 1.27 1.27))))
      (property "Footprint" "" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
      (property "Datasheet" "" (at 0 0 0) (hide yes) (effects (font (size 1.27 1.27))))
      (symbol "GND_0_1"
        (polyline (pts (xy 0 0) (xy 0 -1.27))
          (stroke (width 0) (type default)) (fill (type none)))
        (polyline (pts (xy -1.27 -1.27) (xy 1.27 -1.27))
          (stroke (width 0) (type default)) (fill (type none))))
      (symbol "GND_1_1"
        (pin power_in line (at 0 0 270) (length 0) hide
          (name "GND" (effects (font (size 1.27 1.27))))
          (number "1" (effects (font (size 1.27 1.27)))))))"""


def _uid() -> str:
    return str(uuid.uuid4())


def _wire(x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        f"  (wire (pts (xy {x1} {y1}) (xy {x2} {y2}))"
        f' (stroke (width 0) (type default)) (uuid "{_uid()}"))'
    )


def _bus(x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        f"  (bus (pts (xy {x1} {y1}) (xy {x2} {y2}))"
        f' (stroke (width 0) (type default)) (uuid "{_uid()}"))'
    )


def _junction(x: float, y: float) -> str:
    return f'  (junction (at {x} {y}) (diameter 0) (color 0 0 0 0) (uuid "{_uid()}"))'


def _label(text: str, x: float, y: float) -> str:
    return (
        f'  (label "{text}" (at {x} {y} 0)'
        f" (effects (font (size 1.27 1.27)) (justify left bottom))"
        f' (uuid "{_uid()}"))'
    )


def _global_label(text: str, x: float, y: float) -> str:
    return (
        f'  (global_label "{text}" (shape input) (at {x} {y} 0)'
        f" (effects (font (size 1.27 1.27)) (justify left))"
        f' (uuid "{_uid()}"))'
    )


def _hierarchical_label(text: str, x: float, y: float) -> str:
    return (
        f'  (hierarchical_label "{text}" (shape input) (at {x} {y} 0)'
        f" (effects (font (size 1.27 1.27)) (justify left))"
        f' (uuid "{_uid()}"))'
    )


def _no_connect(x: float, y: float) -> str:
    return f'  (no_connect (at {x} {y}) (uuid "{_uid()}"))'


def _resistor(ref: str, x: float, y: float) -> str:
    return (
        f'  (symbol (lib_id "Device:R_Small") (at {x} {y} 0) (unit 1)\n'
        "    (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no)\n"
        f'    (uuid "{_uid()}")\n'
        f'    (property "Reference" "{ref}" (at {x + 2.54} {y - 1.54} 0)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Value" "10k" (at {x + 2.54} {y + 1.54} 0)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Footprint" "" (at {x} {y} 0) (hide yes)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Datasheet" "" (at {x} {y} 0) (hide yes)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (pin "1" (uuid "{_uid()}"))\n'
        f'    (pin "2" (uuid "{_uid()}"))\n'
        f'    (instances (project "t" (path "/{_ROOT_UUID}" (reference "{ref}") (unit 1)))))'
    )


def _power(x: float, y: float) -> str:
    return (
        f'  (symbol (lib_id "power:GND") (at {x} {y} 0) (unit 1)\n'
        "    (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no)\n"
        f'    (uuid "{_uid()}")\n'
        f'    (property "Reference" "#PWR01" (at {x} {y + 3.81} 0) (hide yes)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Value" "GND" (at {x} {y - 3.81} 0)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Footprint" "" (at {x} {y} 0) (hide yes)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (property "Datasheet" "" (at {x} {y} 0) (hide yes)'
        " (effects (font (size 1.27 1.27))))\n"
        f'    (pin "1" (uuid "{_uid()}"))\n'
        '    (instances (project "t" (path "/'
        f'{_ROOT_UUID}" (reference "#PWR01") (unit 1)))))'
    )


def _sheet(pin_x: float, pin_y: float) -> str:
    """A 25.4 mm sheet whose single pin sits at the absolute (pin_x, pin_y)."""
    origin_x = pin_x - 25.4
    origin_y = pin_y - 12.7
    return (
        "  (sheet\n"
        f"    (at {origin_x} {origin_y}) (size 25.4 25.4)\n"
        "    (stroke (width 0) (type dash)) (fill (type none))\n"
        f'    (uuid "{_uid()}")\n'
        '    (property "Sheet name" "SUB" (at 0 0 0) (show_name no)'
        " (do_not_autoplace yes) (effects (font (size 1.27 1.27)) (justify left)))\n"
        '    (property "Sheet file" "sub.kicad_sch" (at 0 0 0) (show_name no)'
        " (do_not_autoplace yes) (effects (font (size 1.27 1.27)) (justify left)))\n"
        f'    (pin "IN" input (at {pin_x} {pin_y} 0) (uuid "{_uid()}")'
        " (effects (font (size 1.27 1.27)) (justify left)))\n"
        f'    (instances (project "t" (path "/{_ROOT_UUID}" (page "2")))))'
    )


def _schematic(*body: str) -> str:
    return (
        '(kicad_sch (version 20260306) (generator "kcaa") (generator_version "0.2.0")\n'
        f'  (uuid "{_ROOT_UUID}")\n'
        '  (paper "A4")\n'
        "  (lib_symbols\n"
        f"{_LIB_SYMBOLS}\n"
        "  )\n" + "\n".join(body) + "\n"
        '  (sheet_instances (path "/" (page "1")))\n'
        "  (embedded_fonts no)\n"
        ")\n"
    )


def _write(path: Path, *body: str) -> str:
    path.write_text(_schematic(*body), encoding="utf-8")
    return str(path)


def _junction_positions(path: str) -> list[dict[str, float]]:
    from kcaa.utils.netlist_parser import extract_netlist

    return extract_netlist(path)["junctions"]


# The parser unions pins, labels and power pins onto wire interiors
# unconditionally, and (since #362) unions every wire through a junction
# dot.  These tests still assert structure rather than netlist diffs: the
# keep rule is about which junctions the tools leave on disk, and
# ``nets`` equality before/after a delete is not the property under test.
# The structural assertions (``candidates == []``, ``deleted_count == 0``,
# the junction still on disk) are the real evidence for the keep rule.


def _pin_mtime(path: str) -> int:
    """Set and return an old, known mtime so a rewrite is unambiguous."""
    stamp = 1_600_000_000_000_000_000
    os.utime(path, ns=(stamp, stamp))
    return stamp


class _MockMCP:
    """Minimal FastMCP stand-in that captures @mcp.tool()-decorated functions."""

    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


@pytest.fixture(scope="module")
def tools() -> dict:
    from kcaa.tools.wire_edit_tools import register_wire_edit_tools

    mock = _MockMCP()
    register_wire_edit_tools(mock)
    return mock.tools


def _delete(tools: dict, path: str, points: list[dict], **kwargs) -> dict:
    return asyncio.run(
        tools["delete_junctions_from_schematic"](
            schematic_path=path,
            points=points,
            **kwargs,
        )
    )


def _prune(tools: dict, path: str, **kwargs) -> dict:
    return asyncio.run(tools["prune_orphan_junctions"](schematic_path=path, **kwargs))


# ---------------------------------------------------------------------------
# delete_junctions_from_schematic
# ---------------------------------------------------------------------------


class TestDeleteJunctionsValidation:
    def test_wrong_extension(self, tools):
        result = _delete(tools, "/tmp/bad.txt", [{"x": 0.0, "y": 0.0}])
        assert "error" in result

    def test_file_not_found(self, tools):
        result = _delete(tools, "/tmp/no_such_junctions.kicad_sch", [{"x": 0.0, "y": 0.0}])
        assert "error" in result

    def test_empty_points_list(self, tools):
        result = _delete(tools, "/tmp/anything.kicad_sch", [])
        assert "error" in result

    def test_non_finite_coordinate(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": float("inf"), "y": 10.0}])
        assert "error" in result
        assert "index 0" in result["error"]

    def test_missing_coordinate_key(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": 10.0}])
        assert "error" in result
        assert "index 0" in result["error"]


class TestDeleteJunctionsBehaviour:
    def test_deletes_exact_junction(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _junction(10.0, 20.0),
            _junction(30.0, 40.0),
        )
        before = Path(path).read_bytes()

        result = _delete(tools, path, [{"x": 10.0, "y": 20.0}])

        assert result["success"] is True
        assert result["deleted_count"] == 1
        assert result["deleted"] == [{"x": 10.0, "y": 20.0}]
        assert result["file_modified"] == path
        assert result["backup_path"] == path + ".bak"
        assert os.path.isfile(path + ".bak")
        assert Path(path + ".bak").read_bytes() == before
        assert _junction_positions(path) == [{"x": 30.0, "y": 40.0}]

    def test_tolerance_accepts_near_point(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": 10.005, "y": 10.005}])

        assert result["success"] is True
        assert result["deleted"] == [{"x": 10.0, "y": 10.0}]

    def test_tolerance_can_be_tightened(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": 10.005, "y": 10.005}], tolerance=0.001)

        assert "error" in result
        assert result["not_found"] == [0]
        assert _junction_positions(path) == [{"x": 10.0, "y": 10.0}]

    def test_reports_not_found_indices(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(
            tools,
            path,
            [{"x": 10.0, "y": 10.0}, {"x": 99.0, "y": 99.0}],
        )

        assert result["success"] is True
        assert result["deleted_count"] == 1
        assert result["not_found"] == [1]

    def test_no_match_uses_error_and_not_found_shape(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": 99.0, "y": 99.0}])

        assert "error" in result
        assert result["not_found"] == [0]

    def test_duplicate_points_both_report_found(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(
            tools,
            path,
            [{"x": 10.0, "y": 10.0}, {"x": 10.0, "y": 10.0}],
        )

        assert result["deleted_count"] == 1
        assert "not_found" not in result
        assert _junction_positions(path) == []

    @pytest.mark.parametrize(
        ("offset", "deletes"),
        [(0.009999, True), (0.01, True), (0.010001, False)],
    )
    def test_tolerance_boundary_is_inclusive(self, tools, tmp_path, offset, deletes):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        result = _delete(tools, path, [{"x": 10.0 + offset, "y": 10.0}])

        if deletes:
            assert result["deleted_count"] == 1
        else:
            assert "error" in result
            assert result["not_found"] == [0]
            assert _junction_positions(path) == [{"x": 10.0, "y": 10.0}]

    def test_second_identical_delete_is_a_noop(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(10.0, 10.0))
        assert _delete(tools, path, [{"x": 10.0, "y": 10.0}])["deleted_count"] == 1

        stamp = _pin_mtime(path)
        before = Path(path).read_bytes()

        second = _delete(tools, path, [{"x": 10.0, "y": 10.0}])

        assert "error" in second
        assert second["not_found"] == [0]
        assert Path(path).read_bytes() == before
        assert os.stat(path).st_mtime_ns == stamp

    def test_not_found_with_two_junctions_at_one_point(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _junction(10.0, 10.0),
            _junction(10.0, 10.0),
        )
        result = _delete(
            tools,
            path,
            [{"x": 10.0, "y": 10.0}, {"x": 99.0, "y": 99.0}],
        )

        assert result["success"] is True
        assert result["deleted_count"] == 2
        assert result["not_found"] == [1]
        assert _junction_positions(path) == []

    def test_coincident_junctions_are_all_deleted(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _junction(10.0, 10.0),
            _junction(10.0, 10.0),
        )
        result = _delete(tools, path, [{"x": 10.0, "y": 10.0}])

        assert result["deleted_count"] == 2
        assert _junction_positions(path) == []


# ---------------------------------------------------------------------------
# prune_orphan_junctions — category keep cases
# ---------------------------------------------------------------------------


class TestPruneKeepsReferencedJunctions:
    def test_keeps_t_junction(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 100.0, 100.0),
            _wire(100.0, 100.0, 110.0, 100.0),
            _wire(100.0, 100.0, 100.0, 90.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["success"] is True
        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert result["junction_count"] == 1
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_pin_and_two_wire_ends(self, tools, tmp_path):
        # R1 at (100, 100): pin 1 is at (100, 97.46).
        path = _write(
            tmp_path / "design.kicad_sch",
            _resistor("R1", 100.0, 100.0),
            _wire(90.0, 97.46, 100.0, 97.46),
            _wire(100.0, 97.46, 110.0, 97.46),
            _junction(100.0, 97.46),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 97.46}]

    def test_keeps_pin_two_wires_and_label(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _resistor("R1", 100.0, 100.0),
            _wire(90.0, 97.46, 100.0, 97.46),
            _wire(100.0, 97.46, 110.0, 97.46),
            _label("NET_A", 100.0, 97.46),
            _junction(100.0, 97.46),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 97.46}]

    def test_keeps_global_label_and_two_wire_ends(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 100.0, 100.0),
            _wire(100.0, 100.0, 110.0, 100.0),
            _global_label("GLOBAL_A", 100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_hierarchical_label_and_two_wire_ends(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 100.0, 100.0),
            _wire(100.0, 100.0, 110.0, 100.0),
            _hierarchical_label("HIER_A", 100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_sheet_pin_and_two_wire_ends(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _sheet(76.2, 63.5),
            _wire(70.0, 63.5, 76.2, 63.5),
            _wire(76.2, 63.5, 80.0, 63.5),
            _junction(76.2, 63.5),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 76.2, "y": 63.5}]

    def test_keeps_sheet_pin_with_one_wire_end(self, tools, tmp_path):
        # A sheet pin alone already forbids deletion, regardless of wire count.
        path = _write(
            tmp_path / "design.kicad_sch",
            _sheet(76.2, 63.5),
            _wire(70.0, 63.5, 76.2, 63.5),
            _junction(76.2, 63.5),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 76.2, "y": 63.5}]

    def test_keeps_power_pin_and_two_wire_ends(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _power(120.0, 120.0),
            _wire(110.0, 120.0, 120.0, 120.0),
            _wire(120.0, 120.0, 130.0, 120.0),
            _junction(120.0, 120.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 120.0, "y": 120.0}]

    def test_keeps_local_label_alone_with_single_wire(self, tools, tmp_path):
        # One wire passes through the point: the wire count alone would allow
        # deletion, so the label is the only thing keeping the junction.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _label("NET_A", 100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_global_label_alone_with_single_wire(self, tools, tmp_path):
        # As above, but only the global-label list can keep this junction.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _global_label("GLOBAL_A", 100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_hierarchical_label_alone_with_single_wire(self, tools, tmp_path):
        # As above, but only the hierarchical-label list can keep it.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _hierarchical_label("HIER_A", 100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_keeps_power_pin_alone_with_single_wire(self, tools, tmp_path):
        # The wire passes through the GND pin tip, so wires == 1; only the
        # power-symbol pin forbids deletion.
        path = _write(
            tmp_path / "design.kicad_sch",
            _power(120.0, 120.0),
            _wire(110.0, 120.0, 130.0, 120.0),
            _junction(120.0, 120.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 120.0, "y": 120.0}]


# ---------------------------------------------------------------------------
# prune_orphan_junctions — conservative two-condition rule (issue #354)
# ---------------------------------------------------------------------------


class TestPruneConservativeRule:
    """The seven rule cases from the issue.

    KiCad attaches conductors mid-segment, so at most one endpoint at the
    point does not prove the junction is redundant: a crossing, an unsplit
    T and a bus tap all rely on the dot.  The keep rule is therefore
    structural; see the module-level note on why ``nets`` cannot witness it.
    """

    def test_pin_on_wire_interior_is_kept(self, tools, tmp_path):
        # R1 pin 1 at (100, 97.46) lands mid-wire; the wire is never split.
        path = _write(
            tmp_path / "design.kicad_sch",
            _resistor("R1", 100.0, 100.0),
            _wire(90.0, 97.46, 110.0, 97.46),
            _junction(100.0, 97.46),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 97.46}]

    def test_two_wires_crossing_is_kept(self, tools, tmp_path):
        # '+' geometry: no wire endpoint at the centre, only two interiors.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _wire(100.0, 90.0, 100.0, 110.0),
            _label("LEFT", 90.0, 100.0),
            _label("TOP", 100.0, 90.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_wire_ending_on_another_wire_interior_is_kept(self, tools, tmp_path):
        # Unsplit T: the branch wire ends inside the main wire's body.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _wire(100.0, 100.0, 100.0, 90.0),
            _label("MAIN", 90.0, 100.0),
            _label("BRANCH", 100.0, 90.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_single_wire_passing_through_is_deleted(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        result = _prune(tools, path, dry_run=False)

        assert result["deleted"] == [{"x": 100.0, "y": 100.0}]
        assert _junction_positions(path) == []

    def test_single_wire_end_is_deleted(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        result = _prune(tools, path, dry_run=False)

        assert result["deleted"] == [{"x": 100.0, "y": 100.0}]
        assert _junction_positions(path) == []

    def test_junction_with_no_geometry_is_deleted(self, tools, tmp_path):
        path = _write(tmp_path / "design.kicad_sch", _junction(200.0, 200.0))
        result = _prune(tools, path, dry_run=False)

        assert result["deleted"] == [{"x": 200.0, "y": 200.0}]
        assert _junction_positions(path) == []

    def test_two_collinear_wire_ends_are_kept(self, tools, tmp_path):
        # Deliberately conservative.  Measured: two collinear wires with
        # coincident endpoints are one net with the dot, without it, and with
        # no dot ever present — the dot is redundant here.  The keep is a
        # conservatism choice (a stray green dot is harmless; deleting a dot
        # that mattered would split a net), not a connectivity requirement.
        # Do not tighten this to a bare connection count.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 100.0, 100.0),
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_bus_t_junction_is_kept(self, tools, tmp_path):
        # Horizontal and vertical buses meet at the dot: a bus T is a
        # conductor node, so deleting the junction would split the bus.
        path = _write(
            tmp_path / "design.kicad_sch",
            _bus(90.0, 100.0, 100.0, 100.0),
            _bus(100.0, 100.0, 100.0, 90.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["candidates"] == []
        assert result["deleted_count"] == 0
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

    def test_bus_t_attachment_counts_two_buses(self, tools, tmp_path):
        # The dry-run payload cannot show a kept junction, so pin the
        # attachment counts the rule acts on: two buses, zero wires.
        from kcaa.tools.wire_edit_tools import _junction_attachment

        path = _write(
            tmp_path / "design.kicad_sch",
            _bus(90.0, 100.0, 100.0, 100.0),
            _bus(100.0, 100.0, 100.0, 90.0),
            _junction(100.0, 100.0),
        )
        from kcaa.utils.netlist_parser import extract_netlist

        buses = [
            (b["start"]["x"], b["start"]["y"], b["end"]["x"], b["end"]["y"])
            for b in extract_netlist(path)["buses"]
        ]

        assert _junction_attachment(100.0, 100.0, [], buses, [], [], 0.01) == (
            0,
            2,
            False,
            False,
        )

    def test_single_bus_passing_through_is_a_candidate(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _bus(90.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path)

        assert result["candidates"] == [
            {
                "x": 100.0,
                "y": 100.0,
                "wires": 0,
                "buses": 1,
                "has_pin": False,
                "has_label": False,
            }
        ]

    def test_candidate_reports_wires_and_attachment_flags(self, tools, tmp_path):
        # One wire passing through, nothing else: wires=1, no pin, no label.
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        result = _prune(tools, path)

        assert result["candidates"] == [
            {
                "x": 100.0,
                "y": 100.0,
                "wires": 1,
                "buses": 0,
                "has_pin": False,
                "has_label": False,
            }
        ]

    def test_counts_diagonal_wire_interior(self, tools, tmp_path):
        # A wire need not be axis-aligned; its interior still counts as one
        # touching wire (so the dot is a candidate, not a no-geometry dot).
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 90.0, 110.0, 110.0),
            _junction(100.0, 100.0),
        )
        result = _prune(tools, path)

        assert result["candidates"] == [
            {
                "x": 100.0,
                "y": 100.0,
                "wires": 1,
                "buses": 0,
                "has_pin": False,
                "has_label": False,
            }
        ]


# ---------------------------------------------------------------------------
# prune_orphan_junctions — write behaviour
# ---------------------------------------------------------------------------


class TestPruneDryRunAndWrites:
    def test_dry_run_is_the_default(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        result = _prune(tools, path)

        assert result["dry_run"] is True
        assert "deleted_count" not in result
        assert "file_modified" not in result

    def test_dry_run_leaves_file_byte_identical_and_mtime_unchanged(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
            _junction(200.0, 200.0),
        )
        stamp = _pin_mtime(path)
        before = Path(path).read_bytes()

        result = _prune(tools, path, dry_run=True)

        assert result["success"] is True
        assert result["junction_count"] == 2
        assert len(result["candidates"]) == 2
        assert Path(path).read_bytes() == before
        assert os.stat(path).st_mtime_ns == stamp
        assert not os.path.exists(path + ".bak")

    def test_dry_run_false_deletes_and_backs_up(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        before = Path(path).read_bytes()

        result = _prune(tools, path, dry_run=False)

        assert result["dry_run"] is False
        assert result["deleted_count"] == 1
        assert result["deleted"] == [{"x": 100.0, "y": 100.0}]
        assert result["file_modified"] == path
        assert result["backup_path"] == path + ".bak"
        assert os.path.isfile(path + ".bak")
        assert Path(path + ".bak").read_bytes() == before
        assert _junction_positions(path) == []

    def test_second_prune_deletes_nothing_and_does_not_rewrite(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
        )
        first = _prune(tools, path, dry_run=False)
        assert first["deleted_count"] == 1

        stamp = _pin_mtime(path)
        before = Path(path).read_bytes()

        second = _prune(tools, path, dry_run=False)

        assert second["deleted_count"] == 0
        assert second["deleted"] == []
        assert second["file_modified"] is None
        assert second["backup_path"] is None
        assert Path(path).read_bytes() == before
        assert os.stat(path).st_mtime_ns == stamp

    def test_coincident_junctions_are_all_pruned(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
            _junction(100.0, 100.0),
        )

        result = _prune(tools, path, dry_run=False)

        assert result["deleted_count"] == 2
        assert result["deleted"] == [{"x": 100.0, "y": 100.0}] * 2
        assert _junction_positions(path) == []

    def test_delete_all_wires_then_prune(self, tools, tmp_path):
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(90.0, 100.0, 100.0, 100.0),
            _wire(100.0, 100.0, 110.0, 100.0),
            _wire(100.0, 100.0, 100.0, 90.0),
            _junction(100.0, 100.0),
        )
        wires = [
            {"start_x": 90.0, "start_y": 100.0, "end_x": 100.0, "end_y": 100.0},
            {"start_x": 100.0, "start_y": 100.0, "end_x": 110.0, "end_y": 100.0},
            {"start_x": 100.0, "start_y": 100.0, "end_x": 100.0, "end_y": 90.0},
        ]
        wire_result = asyncio.run(
            tools["delete_wire_from_schematic"](schematic_path=path, wires=wires)
        )
        assert wire_result["deleted_count"] == 3
        assert _junction_positions(path) == [{"x": 100.0, "y": 100.0}]

        prune_result = _prune(tools, path, dry_run=False)

        assert prune_result["deleted_count"] == 1
        assert prune_result["deleted"] == [{"x": 100.0, "y": 100.0}]
        assert _junction_positions(path) == []

    def test_analysis_after_prune_shows_no_junction_at_pruned_points(self, tools, tmp_path):
        # One orphan (a single wire end) and one T-tap (three wire ends).
        path = _write(
            tmp_path / "design.kicad_sch",
            _wire(100.0, 100.0, 110.0, 100.0),
            _junction(100.0, 100.0),
            _wire(120.0, 100.0, 130.0, 100.0),
            _wire(130.0, 100.0, 140.0, 100.0),
            _wire(130.0, 100.0, 130.0, 90.0),
            _junction(130.0, 100.0),
        )
        result = _prune(tools, path, dry_run=False)

        assert result["deleted"] == [{"x": 100.0, "y": 100.0}]
        remaining = {(j["x"], j["y"]) for j in _junction_positions(path)}
        assert (100.0, 100.0) not in remaining
        assert (130.0, 100.0) in remaining


class TestParserSingleElementNormalization:
    """A file with exactly one bus / no-connect is a bare node, not a list.

    skip exposes the element itself in that case, so extraction must
    normalize both wrapper shapes or the item is silently dropped.
    """

    def test_single_bus_is_extracted(self, tmp_path):
        from kcaa.utils.netlist_parser import extract_netlist

        path = _write(
            tmp_path / "design.kicad_sch",
            _bus(90.0, 100.0, 110.0, 100.0),
        )

        assert extract_netlist(path)["buses"] == [
            {"start": {"x": 90.0, "y": 100.0}, "end": {"x": 110.0, "y": 100.0}}
        ]

    def test_single_no_connect_is_extracted(self, tmp_path):
        from kcaa.utils.netlist_parser import SchematicParser

        path = _write(tmp_path / "design.kicad_sch", _no_connect(30.0, 40.0))
        parser = SchematicParser(path)
        parser.parse_geometry()

        assert parser.no_connects == [{"x": 30.0, "y": 40.0}]


class TestPruneValidation:
    def test_wrong_extension(self, tools):
        result = _prune(tools, "/tmp/bad.txt")
        assert "error" in result

    def test_file_not_found(self, tools):
        result = _prune(tools, "/tmp/no_such_prune.kicad_sch")
        assert "error" in result
