"""Per-unit pin extraction for multi-unit symbols (issue #377).

skip's ``Symbol.pin`` indexes the lib symbol's sub-symbols with
``lib_symbol.symbol[unit - 1]``.  That index is only correct when the
symbol has no shared ``<NAME>_0_<style>`` sub-symbol; with one (the normal
KiCad layout) every unit is off by one, unit 1 yields no wrappers, and the
old fallback enumerated *every* pin of the library symbol at each unit's
anchor (ghost pins).  See ``docs/skip_library_notes.md`` §7.

Fixtures:
* ``multi_unit_three.kicad_sch`` — three-unit symbol ``Fixture:SPLIT3``
  placed as U1 units 1/2/3 at three different anchors; each unit has three
  pins and a real wire (two segments, split at the middle pin) plus a local
  label.  Lib sub-symbols are ``SPLIT3_0_0`` (shared graphics),
  ``SPLIT3_1_1`` (pins 1/2/3), ``SPLIT3_2_1`` (4/5/6), ``SPLIT3_3_1``
  (7/8/9), so the naive ``symbol[unit - 1]`` index is deliberately wrong.
* ``multi_unit_three.netlist`` — golden netlist produced by
  ``kicad-cli`` 10.0.6 (``KiCad 10.0.6``) with::

      kicad-cli sch export netlist --format kicadsexpr \\
          -o multi_unit_three.netlist multi_unit_three.kicad_sch

  The netlist is used as the source of truth for the expected net count
  and memberships; the coordinates below are the lib pin positions
  transformed by the documented CCW placement matrix, cross-checked by
  the wires the CLI accepted.
"""

from collections import defaultdict
import contextlib
import io
import os
from pathlib import Path
import shutil

import pytest
import sexpdata
from sexpdata import Symbol

from kcaa.utils.kicad_cli import find_kicad_cli
from kcaa.utils.netlist_parser import SchematicParser, extract_netlist, net_name_leaf

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURE_DIR / "multi_unit_three.kicad_sch"
GOLDEN = FIXTURE_DIR / "multi_unit_three.netlist"


def _tag(node):
    if isinstance(node, list) and node and isinstance(node[0], Symbol):
        return node[0].value()
    return None


def _golden_nets(path: Path) -> dict[str, set[tuple[str, str]]]:
    """Return ``{net_name: {(ref, pin), ...}}`` from a kicadsexpr netlist."""
    tree = sexpdata.loads(path.read_text(encoding="utf-8"))
    nets_node = next(node for node in tree if _tag(node) == "nets")
    nets: dict[str, set[tuple[str, str]]] = {}
    for net in nets_node[1:]:
        name_node = next(child for child in net if _tag(child) == "name")
        # kicad-cli prefixes local-label nets with the sheet path ("/UA").
        name = str(name_node[1]).lstrip("/")
        members = set()
        for node in net:
            if _tag(node) != "node":
                continue
            ref = next(child for child in node if _tag(child) == "ref")[1]
            pin = next(child for child in node if _tag(child) == "pin")[1]
            members.add((str(ref), str(pin)))
        nets[name] = members
    return nets


def _golden_net_payload(
    nets: dict[str, set[tuple[str, str]]], sheet_prefix: str = ""
) -> dict[str, list[dict[str, str]]]:
    """Render golden nets in the shape ``SchematicParser.apply_nets()`` takes.

    ``sheet_prefix`` models KiCad's sheet-path prefix (``/UA``) so callers
    can prove ``net_name_leaf()`` normalises both spellings to one name.
    """
    return {
        f"{sheet_prefix}{name}": [{"component": ref, "pin": pin} for ref, pin in sorted(members)]
        for name, members in nets.items()
    }


def _pin_world_positions(
    geometry: dict,
) -> dict[tuple[str, str], set[tuple[float, float]]]:
    """Return every world point a ``(ref, pin)`` occupies in the geometry.

    A unit-0 pin is drawn once per placed unit, so one ``(ref, pin)`` can
    map to several points.
    """
    positions: dict[tuple[str, str], set[tuple[float, float]]] = defaultdict(set)
    for ref, comp in geometry["components"].items():
        for unit in comp.get("units", {}).values():
            for pin in unit["pins"]:
                positions[(ref, str(pin["num"]))].add(
                    (round(float(pin["x"]), 4), round(float(pin["y"]), 4))
                )
    return positions


def _wire_endpoints(geometry: dict) -> set[tuple[float, float]]:
    """Return every wire endpoint as a rounded world point."""
    endpoints: set[tuple[float, float]] = set()
    for wire in geometry["wires"]:
        endpoints.add((round(float(wire["start"]["x"]), 4), round(float(wire["start"]["y"]), 4)))
        endpoints.add((round(float(wire["end"]["x"]), 4), round(float(wire["end"]["y"]), 4)))
    return endpoints


@pytest.fixture(scope="module")
def parsed() -> dict:
    return SchematicParser(str(FIXTURE)).parse_geometry()


@pytest.fixture(scope="module")
def netlist() -> dict:
    """Nets now come from ``kicad-cli``; absent, only membership tests skip."""
    if find_kicad_cli() is None:
        pytest.skip("kicad-cli not installed")
    return extract_netlist(str(FIXTURE))


@pytest.fixture(scope="module")
def golden() -> dict[str, set[tuple[str, str]]]:
    return _golden_nets(GOLDEN)


GOLDENS = sorted(FIXTURE_DIR.glob("multi_unit_*.netlist"))

# Path-shaped fragments only: a bare "~" is KiCad's legal unnamed-pin
# marker (``(name "~")`` / ``(pinfunction "~_1")``), not a home directory.
LOCAL_PATH_FRAGMENTS = ("/home/", "/tmp/", "/Users/", "/root/", "~/", "~\\", "\\tmp\\")


def _assert_no_local_path_fragments(text: str, label: str) -> None:
    for fragment in LOCAL_PATH_FRAGMENTS:
        assert fragment not in text, f"{label} leaks local path {fragment!r}"


@pytest.mark.parametrize("golden_path", GOLDENS, ids=lambda path: path.name)
def test_golden_netlist_has_no_local_paths(golden_path: Path) -> None:
    """Committed CLI goldens must be reproducible outside this machine.

    ``kicad-cli`` embeds the absolute source path and the export date.  Both
    are sanitised (basename + fixed timestamp) so a re-export differs only in
    those metadata tokens and the repository never records a home/temp path.
    """
    text = golden_path.read_text(encoding="utf-8")
    _assert_no_local_path_fragments(text, golden_path.name)

    tree = sexpdata.loads(text)
    design = next(node for node in tree if _tag(node) == "design")
    source = next(child for child in design if _tag(child) == "source")
    date = next(child for child in design if _tag(child) == "date")
    assert source[1] == golden_path.with_suffix(".kicad_sch").name
    assert date[1] == "1970-01-01T00:00:00"


def test_golden_guard_allows_unnamed_pin_marker() -> None:
    """``(name "~")`` is valid KiCad content, not a home-directory path."""
    inline = (
        '(export (design (source "inline.kicad_sch") '
        '(date "1970-01-01T00:00:00")) '
        '(libparts (libpart (pins (pin (name "~") (pinfunction "~_1"))))))'
    )
    _assert_no_local_path_fragments(inline, "inline netlist")
    assert '(name "~")' in inline


class TestThreeUnitPins:
    def test_units_and_pin_numbers(self, parsed):
        units = parsed["components"]["U1"]["units"]
        assert set(units) == {"1", "2", "3"}
        got = {key: {pin["num"] for pin in units[key]["pins"]} for key in units}
        assert got == {
            "1": {"1", "2", "3"},
            "2": {"4", "5", "6"},
            "3": {"7", "8", "9"},
        }, f"each unit must own only its own pins, got {got}"

    def test_pin_numbers_do_not_repeat_across_units_for_symbols_without_shared_pins(self, parsed):
        """SPLIT3 has no unit-0 pins, so each pin belongs to exactly one unit.

        This does NOT generalise: a unit-0 pin is drawn in every unit and is
        intentionally repeated across units (see
        ``test_netlist_multi_unit_style0.py``).
        """
        seen: dict[str, str] = {}
        for key, unit in parsed["components"]["U1"]["units"].items():
            for pin in unit["pins"]:
                assert pin["num"] not in seen, (
                    f"pin {pin['num']} reported by units {seen[pin['num']]} and {key}"
                )
                seen[pin["num"]] = key
        assert set(seen) == {str(n) for n in range(1, 10)}

    @pytest.mark.parametrize(
        "unit,pin_number,name,x,y",
        [
            # unit 1 @ (100, 100): lib x -10.16, lib y +2.54/0/-2.54
            ("1", "1", "A1", 89.84, 97.46),
            ("1", "2", "A2", 89.84, 100.0),
            ("1", "3", "A3", 89.84, 102.54),
            # unit 2 @ (150, 100): lib x +10.16 (pin points left)
            ("2", "4", "B1", 160.16, 97.46),
            ("2", "5", "B2", 160.16, 100.0),
            ("2", "6", "B3", 160.16, 102.54),
            # unit 3 @ (200, 100): lib y -7.62/-5.08/-2.54
            ("3", "7", "C1", 200.0, 107.62),
            ("3", "8", "C2", 200.0, 105.08),
            ("3", "9", "C3", 200.0, 102.54),
        ],
    )
    def test_pin_world_coordinates(self, parsed, unit, pin_number, name, x, y):
        """Each unit's pins use that unit's anchor, not another unit's."""
        by_num = {pin["num"]: pin for pin in parsed["components"]["U1"]["units"][unit]["pins"]}
        pin = by_num[pin_number]
        assert pin["name"] == name
        assert float(pin["x"]) == pytest.approx(x, abs=1e-6)
        assert float(pin["y"]) == pytest.approx(y, abs=1e-6)

    @pytest.mark.requires_kicad
    def test_net_count_matches_kicad_cli(self, netlist, golden):
        assert len(golden) == 3, "golden fixture should contain three nets"
        assert netlist["net_count"] == len(golden)
        assert netlist["net_count"] == 3

    @pytest.mark.requires_kicad
    def test_nets_match_kicad_cli(self, netlist, golden):
        got = {
            net_name_leaf(name): {(pin["component"], pin["pin"]) for pin in pins}
            for name, pins in netlist["nets"].items()
        }
        assert got == golden

    @pytest.mark.requires_kicad
    def test_key_net_members(self, netlist):
        nets = {
            net_name_leaf(name): {(pin["component"], pin["pin"]) for pin in pins}
            for name, pins in netlist["nets"].items()
        }
        assert nets["UA"] == {("U1", "1"), ("U1", "2"), ("U1", "3")}
        assert nets["UB"] == {("U1", "4"), ("U1", "5"), ("U1", "6")}
        assert nets["UC"] == {("U1", "7"), ("U1", "8"), ("U1", "9")}

    @pytest.mark.parametrize("sheet_prefix", ["", "/"], ids=["leaf", "sheet-prefixed"])
    def test_golden_nets_match_pin_geometry_without_cli(self, sheet_prefix):
        """Committed golden nets must land on the per-unit pin tips.

        No ``kicad-cli`` involved: the golden is the export's source of
        truth, ``apply_nets()`` installs it, and ``point_to_net`` is derived
        from ``parse_geometry()``.  Each pin is placed once here, so its tip
        must be the exact wire endpoint KiCad drew for that net and
        ``point_to_net`` at that point must carry the golden name.  A wrong
        anchor moves the tip off the wire, failing both checks; a name-only
        comparison would still pass because the pin's export membership is
        installed by ``apply_nets()``.  ``sheet_prefix`` proves the
        comparison is stable before and after ``net_name_leaf()``
        normalisation.
        """
        golden_nets = _golden_nets(GOLDEN)
        parser = SchematicParser(str(FIXTURE))
        with contextlib.redirect_stdout(io.StringIO()):
            geometry = parser.parse_geometry()
            parser.apply_nets(_golden_net_payload(golden_nets, sheet_prefix))
            parsed = parser.to_dict()

        # Fixture guard; membership is installed verbatim by apply_nets(), so
        # asserting net_count/nets here would only echo the input.
        assert len(golden_nets) == 3, "golden fixture should contain three nets"

        expected: dict[tuple[str, str], set[str]] = defaultdict(set)
        for net, members in golden_nets.items():
            for member in members:
                expected[member].add(net)

        positions = _pin_world_positions(geometry)
        endpoints = _wire_endpoints(geometry)
        for member, nets in expected.items():
            assert member in positions, f"{member} has no pin geometry"
            points = positions[member]
            assert points <= set(parsed["point_to_net"]), (
                f"{member} tips {sorted(points)} missing from point_to_net: "
                f"{sorted(points - set(parsed['point_to_net']))}"
            )
            for point in sorted(points):
                resolved = net_name_leaf(parsed["point_to_net"][point])
                assert resolved in nets, (
                    f"{member} at {point} resolves to {resolved!r}, expected one of {sorted(nets)}"
                )
                assert point in endpoints, (
                    f"{member} at {point} resolves to {resolved!r} but is not on a wire endpoint"
                )


ECC83_DEMO = os.path.join(
    os.environ.get("KICAD_APP_PATH", ""),
    "share",
    "kicad",
    "demos",
    "ecc83",
    "ecc83-pp.kicad_sch",
)


@pytest.mark.skipif(
    not os.environ.get("KICAD_APP_PATH") or not os.path.isfile(ECC83_DEMO),
    reason="KiCad demo project not installed (KICAD_APP_PATH)",
)
class TestEcc83DemoMultiUnit:
    """Real KiCad 10 demo: ECC83 is a three-unit valve symbol.

    Before #377: units 1/2 reported all nine lib pins (including ghost
    heater pins at their anchors) and unit 3 reported unit 1's A/G/K pins.
    """

    @pytest.fixture(scope="class")
    def demo(self, tmp_path_factory) -> dict:
        # Copy outside the repo: parsing must never touch installed data.
        workdir = tmp_path_factory.mktemp("ecc83-demo")
        copied = workdir / Path(ECC83_DEMO).name
        shutil.copyfile(ECC83_DEMO, copied)
        return SchematicParser(str(copied)).parse_geometry()

    def test_unit_pin_sets(self, demo):
        units = demo["components"]["U1"]["units"]
        assert set(units) == {"1", "2", "3"}
        assert {pin["name"] for pin in units["1"]["pins"]} == {"A", "G", "K"}
        assert {pin["name"] for pin in units["2"]["pins"]} == {"A", "G", "K"}
        assert {pin["name"] for pin in units["3"]["pins"]} == {"F1", "F2"}

    def test_heater_pin_tips(self, demo):
        by_num = {pin["num"]: pin for pin in demo["components"]["U1"]["units"]["3"]["pins"]}
        assert float(by_num["4"]["x"]) == pytest.approx(60.96, abs=1e-6)
        assert float(by_num["4"]["y"]) == pytest.approx(86.36, abs=1e-6)
        assert float(by_num["9"]["x"]) == pytest.approx(63.5, abs=1e-6)
        assert float(by_num["9"]["y"]) == pytest.approx(86.36, abs=1e-6)
        assert float(by_num["5"]["x"]) == pytest.approx(66.04, abs=1e-6)
        assert float(by_num["5"]["y"]) == pytest.approx(86.36, abs=1e-6)

    def test_no_ghost_pins_in_other_units(self, demo):
        units = demo["components"]["U1"]["units"]
        assert {pin["num"] for pin in units["1"]["pins"]} == {"6", "7", "8"}
        assert {pin["num"] for pin in units["2"]["pins"]} == {"1", "2", "3"}
        assert {pin["num"] for pin in units["3"]["pins"]} == {"4", "5", "9"}
