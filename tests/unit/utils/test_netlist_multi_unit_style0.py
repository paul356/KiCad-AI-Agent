"""Style-0 / unit-0 pin selection across unit, style and De Morgan views.

Issue #377 scopes a placed symbol's lib pins by KiCad's sub-symbol names
``<NAME>_<unit>_<style>``, selecting ``unit ∈ {0, U}`` and
``style ∈ {0, B}``.  This fixture exercises the three cases the SPLIT3
fixture cannot:

* ``STYLE0_0_0`` pin 1 — unit 0 *and* style 0, shared by every unit and
  every body style;
* ``STYLE0_1_0`` pin 8 — unit 1 only, but style 0: it must appear in both
  the style-1 and the De Morgan style-2 view of unit 1 and nowhere in
  unit 2;
* the De Morgan style-2 body (``STYLE0_1_2``) itself.

Layout (all placements are real, with wires and labels):

* U1 unit 1, body style 1 @ (100, 100)
* U1 unit 2, body style 1 @ (150, 100)
* U2 unit 1, body style 2 @ (200, 100)  (De Morgan, declared via
  ``(body_styles demorgan)``)

Lib pins: ``STYLE0_0_0`` pin 1 ``COM`` (unit 0 and style 0: shared by
every unit and every body style), ``STYLE0_1_0`` pin 8 ``VCC`` (unit 1,
style 0: unit-specific but present in styles 1 and 2),
``STYLE0_1_1`` pins 2/3, ``STYLE0_2_1`` pins 4/5, ``STYLE0_1_2`` pins 6/7.
Each view must select COM plus only its own unit/style pins, and VCC in
both unit-1 body styles but not in unit 2.

Golden ``multi_unit_style0.netlist`` was produced by KiCad 10.0.6:

    kicad-cli sch export netlist --format kicadsexpr \
        -o multi_unit_style0.netlist multi_unit_style0.kicad_sch

kicad-cli repeats the shared pin in each unit's net (``/COM_A`` and
``/COM_B`` both contain ``U1`` pin 1), which is what the per-unit pin
lists assert here.  ``netlist_parser`` collapses pins by ``(ref, pin)``,
so its net nodes cannot represent that repetition; see
``docs/skip_library_notes.md`` §7 known limitations.
"""

from pathlib import Path

import pytest
import sexpdata
from sexpdata import Symbol

from kcaa.utils.netlist_parser import SchematicParser

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURE_DIR / "multi_unit_style0.kicad_sch"
GOLDEN = FIXTURE_DIR / "multi_unit_style0.netlist"


def _tag(node):
    if isinstance(node, list) and node and isinstance(node[0], Symbol):
        return node[0].value()
    return None


def _golden_nets(path: Path) -> dict[str, set[tuple[str, str]]]:
    tree = sexpdata.loads(path.read_text(encoding="utf-8"))
    nets_node = next(node for node in tree if _tag(node) == "nets")
    nets: dict[str, set[tuple[str, str]]] = {}
    for net in nets_node[1:]:
        name = str(next(child for child in net if _tag(child) == "name")[1])
        nets[name.lstrip("/")] = {
            (
                str(next(child for child in node if _tag(child) == "ref")[1]),
                str(next(child for child in node if _tag(child) == "pin")[1]),
            )
            for node in net
            if _tag(node) == "node"
        }
    return nets


def _golden_ref_pins(nets: dict[str, set[tuple[str, str]]]) -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    for members in nets.values():
        for ref, pin in members:
            refs.setdefault(ref, set()).add(pin)
    return refs


@pytest.fixture(scope="module")
def parsed() -> dict:
    return SchematicParser(str(FIXTURE)).parse()


@pytest.fixture(scope="module")
def golden() -> dict[str, set[tuple[str, str]]]:
    return _golden_nets(GOLDEN)


def _pins(parsed: dict, ref: str, unit: str) -> dict[str, dict]:
    return {pin["num"]: pin for pin in parsed["components"][ref]["units"][unit]["pins"]}


class TestStyle0Views:
    def test_unit_pin_sets(self, parsed):
        assert set(_pins(parsed, "U1", "1")) == {"1", "2", "3", "8"}
        assert set(_pins(parsed, "U1", "2")) == {"1", "4", "5"}
        assert set(_pins(parsed, "U2", "1")) == {"1", "6", "7", "8"}

    @pytest.mark.parametrize(
        "ref,unit,net,x",
        [
            ("U1", "1", "COM_A", 100.0),  # unit 1 / style 1
            ("U1", "2", "COM_B", 150.0),  # unit 2 / style 1
            ("U2", "1", "COM_C", 200.0),  # unit 1 / style 2 (De Morgan)
        ],
    )
    def test_style0_pin_selected_in_every_view(self, parsed, golden, ref, unit, net, x):
        """``STYLE0_0_0`` pin 1 must survive in all three views.

        Its world position proves the instance anchor is applied per view;
        the kicad-cli net named by that wire's label proves the position is
        where the CLI accepted the connection.
        """
        pin = _pins(parsed, ref, unit)["1"]
        assert pin["name"] == "COM"
        assert float(pin["x"]) == pytest.approx(x, abs=1e-6)
        assert float(pin["y"]) == pytest.approx(107.62, abs=1e-6)
        assert golden[net] == {(ref, "1")}

    @pytest.mark.parametrize(
        "ref,unit,net,x",
        [
            ("U1", "1", "VCC_A", 97.46),  # unit 1 / style 1
            ("U2", "1", "VCC_B", 197.46),  # unit 1 / style 2 (De Morgan)
        ],
    )
    def test_unit_specific_style0_pin_in_both_body_styles(self, parsed, golden, ref, unit, net, x):
        """``STYLE0_1_0`` pin 8 belongs to unit 1 only but every body style.

        Both the style-1 and the De Morgan style-2 placement must select it;
        the kicad-cli nets are the source of truth for presence.
        """
        pin = _pins(parsed, ref, unit)["8"]
        assert pin["name"] == "VCC"
        assert float(pin["x"]) == pytest.approx(x, abs=1e-6)
        assert float(pin["y"]) == pytest.approx(89.84, abs=1e-6)
        assert golden[net] == {(ref, "8")}

    def test_unit_specific_style0_pin_absent_from_unit2(self, parsed, golden):
        """A ``_1_0`` pin is unit 1 only: unit 2 must not report it, and
        kicad-cli emits exactly one ``U1 pin 8`` net (the unit-1 one)."""
        assert "8" not in _pins(parsed, "U1", "2")
        assert {name for name, members in golden.items() if ("U1", "8") in members} == {"VCC_A"}

    def test_unit1_style1_selects_only_style1_pins(self, parsed, golden):
        by_num = _pins(parsed, "U1", "1")
        assert by_num["2"]["name"] == "A1"
        assert by_num["3"]["name"] == "A2"
        assert _golden_ref_pins(golden)["U1"] == {"1", "2", "3", "4", "5", "8"}

    def test_unit1_style2_selects_style2_pins(self, parsed, golden):
        by_num = _pins(parsed, "U2", "1")
        assert by_num["6"]["name"] == "D1"
        assert by_num["7"]["name"] == "D2"
        assert _golden_ref_pins(golden)["U2"] == {"1", "6", "7", "8"}

    def test_shared_unit0_pin_repeats_in_each_unit(self, parsed, golden):
        """A unit-0 pin is drawn in every unit — also in kicad-cli.

        The parser reports COM under both U1 units; the golden has U1 pin 1
        in two distinct nets (one per unit placement).
        """
        assert _pins(parsed, "U1", "1")["1"]["name"] == "COM"
        assert _pins(parsed, "U1", "2")["1"]["name"] == "COM"
        assert golden["COM_A"] == {("U1", "1")}
        assert golden["COM_B"] == {("U1", "1")}
        assert golden["COM_C"] == {("U2", "1")}

    def test_golden_net_count(self, golden):
        # COM_A/B/C + VCC_A/B + 6 unconnected pins (U1 2/3/4/5, U2 6/7).
        assert len(golden) == 11
