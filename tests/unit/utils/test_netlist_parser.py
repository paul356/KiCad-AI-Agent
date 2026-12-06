"""
Tests for SchematicParser / netlist_parser pin-angle extraction.
"""

import os
import re

import pytest

from kcaa.utils.netlist_parser import SchematicParser, extract_netlist

# Fixture shared with the tools tests - contains R1…R7 and C1.
FIXTURE = os.path.join(
    os.path.dirname(__file__),
    "..",
    "tools",
    "fixtures",
    "tools_test.kicad_sch",
)


def _all_pins(parsed: dict) -> list:
    """Return a flat list of every pin dict across all components."""
    pins = []
    for comp in parsed["components"].values():
        for unit in (comp.get("units") or {}).values():
            pins.extend(unit.get("pins", []))
    return pins


def _pins_of(comp: dict) -> list:
    """Pins of a component's unit 1 (fixture components are single-unit)."""
    return comp["units"]["1"].get("pins", [])


PIN_TOUCH_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "pin_touch.kicad_sch")
POWER_TOUCH_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "power_touch.kicad_sch")
MID_WIRE_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "mid_wire.kicad_sch")
WIRE_THREE_ENDS_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "wire_three_ends.kicad_sch"
)
WIRE_FOUR_ENDS_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "wire_four_ends.kicad_sch"
)
SINGLE_PIN_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "single_pin_symbol.kicad_sch"
)
JUNCTION_T_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "junction_t.kicad_sch")
JUNCTION_CROSS_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_cross.kicad_sch"
)
JUNCTION_SINGLE_WIRE_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_single_wire.kicad_sch"
)
JUNCTION_FOUR_WAY_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_four_way.kicad_sch"
)
JUNCTION_THREE_MID_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_three_mid.kicad_sch"
)
JUNCTION_ON_BUS_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_on_bus.kicad_sch"
)
JUNCTION_COLLINEAR_FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "junction_collinear.kicad_sch"
)

# ``(junction (at x y) (diameter 0) (color 0 0 0 0) (uuid "…"))`` — the
# fixtures keep every element on one line and nest at most one level, so a
# non-recursive pattern is enough to strip dots for the no-dot variants.
_JUNCTION_ELEMENT = re.compile(r"\(junction\b[^()]*(?:\([^()]*\)[^()]*)*\)")


def _parse_without_junctions(fixture: str, tmp_path) -> dict:
    """Parse a copy of *fixture* with every ``(junction …)`` element removed."""
    with open(fixture, encoding="utf-8") as fh:
        text = fh.read()
    stripped = _JUNCTION_ELEMENT.sub("", text)
    assert stripped != text, f"{fixture} has no junction element to remove"
    assert "(junction" not in stripped, f"junction strip in {fixture} left a dot behind"
    path = tmp_path / (os.path.splitext(os.path.basename(fixture))[0] + "_nodot.kicad_sch")
    path.write_text(stripped, encoding="utf-8")
    return SchematicParser(str(path)).parse()


def _net_of(parsed: dict) -> dict[tuple[str, str], str]:
    """Map ``(component, pin)`` to the net name carrying it."""
    return {
        (p["component"], str(p["pin"])): net for net, pins in parsed["nets"].items() for p in pins
    }


def _pins_in(parsed: dict, net: str) -> set[tuple[str, str]]:
    """Return the ``(component, pin)`` members of *net*."""
    return {(p["component"], str(p["pin"])) for p in parsed["nets"][net]}


@pytest.fixture(scope="module")
def parsed():
    """Parse the fixture schematic once for the whole module."""
    return SchematicParser(FIXTURE).parse()


class TestPinTouchConnectivity:
    """Pin tips touching directly (no wire) form a connection.

    KiCad's connection model places a connection point at every pin tip;
    two pins whose world positions coincide share that point and are on the
    same net without any wire. The fixture places R1 pin 2 at (100, 102.54)
    exactly on top of R2 pin 1, with no wire between them.
    """

    @pytest.fixture(scope="class")
    def touch_parsed(self):
        return SchematicParser(PIN_TOUCH_FIXTURE).parse()

    def test_touching_pins_share_a_world_position(self, touch_parsed):
        """Fixture sanity: the two pins really do occupy the same coordinate,
        otherwise the connectivity assertion below would be vacuous."""
        by_ref = {}
        for ref in ("R1", "R2"):
            for unit in touch_parsed["components"][ref]["units"].values():
                for pin in unit["pins"]:
                    by_ref[(ref, str(pin["num"]))] = (float(pin["x"]), float(pin["y"]))
        assert by_ref[("R1", "2")] == by_ref[("R2", "1")] == (100.0, 102.54)

    def test_touching_pins_land_in_the_same_net(self, touch_parsed):
        """R1 pin 2 and R2 pin 1 touch end-to-end with no wire; they must
        share one net (KiCad connection-point semantics), and that net must
        contain exactly those two pins."""
        net_of = {
            (p["component"], str(p["pin"])): net
            for net, pins in touch_parsed["nets"].items()
            for p in pins
        }
        assert net_of[("R1", "2")] == net_of[("R2", "1")]
        touch_net = net_of[("R1", "2")]
        assert touch_net not in ("Net-(R1-Pin1)", "Net-(R2-Pin2)")
        assert len(touch_parsed["nets"][touch_net]) == 2

    def test_non_touching_pins_stay_separate(self, touch_parsed):
        """R1 pin 1 and R2 pin 2 have no wire and no shared position, so they
        remain distinct single-pin nets."""
        net_of = {
            (p["component"], str(p["pin"])): net
            for net, pins in touch_parsed["nets"].items()
            for p in pins
        }
        assert net_of[("R1", "1")] != net_of[("R2", "2")]
        assert len(touch_parsed["nets"][net_of[("R1", "1")]]) == 1
        assert len(touch_parsed["nets"][net_of[("R2", "2")]]) == 1


class TestPowerSymbolConnectivity:
    """Power symbols (ref #PWR?) declare nets by name at their pin tips.

    KiCad power symbols carry the net name in their Value property and a
    power_in/power_out pin at the library origin; any component pin whose
    tip sits at that coordinate joins the named net even with no wire.
    The fixture reuses the pin_touch geometry (R1 pin 2 touching R1 pin 1
    of R2 at (100, 102.54)) and adds two power:PGND symbols: one on the
    touch point and one on what used to be the isolated R1 pin 1.
    """

    @pytest.fixture(scope="class")
    def power_parsed(self):
        return SchematicParser(POWER_TOUCH_FIXTURE).parse()

    @staticmethod
    def _net_of(parsed):
        return {
            (p["component"], str(p["pin"])): net
            for net, pins in parsed["nets"].items()
            for p in pins
        }

    def test_power_symbols_are_collected(self, power_parsed):
        """Both #PWR? placements survive as separate power symbols, each
        carrying its Value ("PGND") and pin-tip position."""
        ps = power_parsed["power_symbols"]
        assert [p["type"] for p in ps] == ["PGND", "PGND"]
        positions = {(p["position"]["x"], p["position"]["y"]) for p in ps}
        assert positions == {(100.0, 102.54), (100.0, 97.46)}

    def test_component_pins_join_the_named_power_net(self, power_parsed):
        """The touching pair AND the previously isolated R1 pin 1 all land
        on the PGND net — the power symbol's pin tip is a connection point
        at the same world coordinate."""
        net_of = self._net_of(power_parsed)
        assert net_of[("R1", "1")] == "PGND"
        assert net_of[("R1", "2")] == "PGND"
        assert net_of[("R2", "1")] == "PGND"

    def test_isolated_pin_no_longer_reported_as_pin_net(self, power_parsed):
        """The old single-pin auto net Net-(R1-Pin1) must be gone, and the
        PGND net carries all three joining pins."""
        assert "Net-(R1-Pin1)" not in power_parsed["nets"]
        assert len(power_parsed["nets"]["PGND"]) == 3

    def test_unconnected_pin_stays_separate(self, power_parsed):
        """R2 pin 2 has no power symbol and no wire: it remains its own
        single-pin net."""
        assert power_parsed["nets"].get("Net-(R2-Pin2)") == [{"component": "R2", "pin": "2"}]


class TestMidWireAnchorConnectivity:
    """Point items anchored mid-wire connect to that wire's net.

    KiCad connects a label (or pin tip) whose anchor lands ANYWHERE on a
    wire segment — junction dots exist only for wire-to-wire crossings.
    Fixture geometry:

    - wire (100, 102.54) -> (100, 112.46) joining R1 pin 2 and R2 pin 1,
      with local label "MID" anchored at (100, 107.5) — its middle;
    - wire (150, 97.46) -> (150, 105.0) with R3 pin 2 at (150, 102.54)
      and R4 pin 1 at (150, 101.0) — both pin tips on the wire body.
    """

    @pytest.fixture(scope="class")
    def mid_parsed(self):
        return SchematicParser(MID_WIRE_FIXTURE).parse()

    @staticmethod
    def _net_of(parsed):
        return {
            (p["component"], str(p["pin"])): net
            for net, pins in parsed["nets"].items()
            for p in pins
        }

    def test_fixture_label_is_mid_wire(self, mid_parsed):
        """Sanity: the MID label sits strictly between the wire's ends, so
        a coordinate-coincidence-only matcher could never catch it."""
        label = next(l for l in mid_parsed["labels"] if l["text"] == "MID")
        y = label["position"]["y"]
        assert 102.54 < y < 112.46

    def test_mid_wire_label_names_the_whole_wire_net(self, mid_parsed):
        """Both pins of the wire tree land on the label's net, and the
        auto-generated name no longer claims them."""
        net_of = self._net_of(mid_parsed)
        assert net_of[("R1", "2")] == "MID"
        assert net_of[("R2", "1")] == "MID"
        mid_pins = sorted((p["component"], p["pin"]) for p in mid_parsed["nets"]["MID"])
        assert mid_pins == [("R1", "2"), ("R2", "1")]
        assert not any(
            n.startswith("Net")
            and len(ps) > 1
            and ("R1", "2") in [(p["component"], p["pin"]) for p in ps]
            for n, ps in mid_parsed["nets"].items()
        )

    def test_pin_tips_on_wire_body_connect(self, mid_parsed):
        """R3 pin 2 and R4 pin 1 tips sit on the middle of the vertical
        wire; both must join that wire net."""
        net_of = self._net_of(mid_parsed)
        assert net_of[("R3", "1")] == net_of[("R3", "2")] == net_of[("R4", "1")]

    def test_pin_off_wire_stays_separate(self, mid_parsed):
        """R4 pin 2 sits below the wire end and connects to nothing."""
        assert mid_parsed["nets"].get("Net-(R4-Pin2)") == [{"component": "R4", "pin": "2"}]


class TestWireEndpointConnectivity:
    """Coincident wire endpoints connect with no junction dot.

    KiCad joins any number of wire ends that share one coordinate, so
    three or four wires radiating from a point are a single net without a
    dot (unlike a mid-segment crossing, which needs one).
    """

    def test_three_wire_ends_are_one_net(self):
        parsed = SchematicParser(WIRE_THREE_ENDS_FIXTURE).parse()
        assert parsed["junctions"] == []
        net_of = _net_of(parsed)
        net = net_of[("R1", "1")]
        assert net_of[("R2", "2")] == net == net_of[("R3", "1")]
        assert _pins_in(parsed, net) == {("R1", "1"), ("R2", "2"), ("R3", "1")}

    def test_four_wire_ends_are_one_net(self):
        parsed = SchematicParser(WIRE_FOUR_ENDS_FIXTURE).parse()
        assert parsed["junctions"] == []
        net_of = _net_of(parsed)
        net = net_of[("R1", "1")]
        assert net_of[("R2", "2")] == net == net_of[("R3", "1")] == net_of[("R4", "1")]
        assert _pins_in(parsed, net) == {
            ("R1", "1"),
            ("R2", "2"),
            ("R3", "1"),
            ("R4", "1"),
        }


class TestSinglePinSymbolConnectivity:
    """Regression for #251: a single-pin symbol keeps its pin and net.

    ``MGT1`` (``Mechanical:MountingHole_Pad``) has one pin at (100, 100)
    wired to a ``POWER`` label.  skip's single-pin degradation used to drop
    the pin entirely, leaving the component with zero connections.
    """

    @pytest.fixture(scope="class")
    def single_pin_netlist(self):
        return extract_netlist(SINGLE_PIN_FIXTURE)

    def test_component_lists_its_single_pin(self, single_pin_netlist):
        pins = single_pin_netlist["components"]["MGT1"]["units"]["1"]["pins"]
        assert [(p["num"], float(p["x"]), float(p["y"])) for p in pins] == [("1", 100.0, 100.0)]
        assert pins[0]["name"] == "~"  # unnamed-pin marker, per the tool contract
        assert pins[0]["direction"] == "left"

    def test_pin_lands_on_the_labelled_net(self, single_pin_netlist):
        assert single_pin_netlist["nets"]["POWER"] == [{"component": "MGT1", "pin": "1"}]


class TestJunctionConnectivity:
    """Junction dots decide wire-to-wire connectivity.

    ``_build_netlist`` attaches pins, labels and power tips to the wire
    bodies they sit on, and unions each wire's own two ends. What it must
    not assume is that wires meeting anywhere else are connected: KiCad
    marks wire-to-wire connections with a junction dot, so a T-tap's wire
    endpoint landing mid-trunk, or two wires crossing mid-segment, form one
    net only when the ``(junction …)`` element is present. Coincident wire
    endpoints are already joined by the per-wire end union (Step 1) and
    keep that behaviour with or without a dot.
    """

    def test_t_junction_with_dot_joins_trunk_and_branch(self):
        """R3's branch wire ends mid-trunk at the dot; all three trunk/branch
        pins must share one net."""
        parsed = SchematicParser(JUNCTION_T_FIXTURE).parse()
        net_of = _net_of(parsed)
        assert net_of[("R1", "1")] == net_of[("R2", "2")] == net_of[("R3", "2")]
        assert _pins_in(parsed, net_of[("R1", "1")]) == {
            ("R1", "1"),
            ("R2", "2"),
            ("R3", "2"),
        }

    def test_t_junction_without_dot_is_two_nets(self, tmp_path):
        """Removing the same dot leaves the trunk pair and the branch pin on
        separate nets — the dot is the only thing joining them."""
        parsed = _parse_without_junctions(JUNCTION_T_FIXTURE, tmp_path)
        net_of = _net_of(parsed)
        assert net_of[("R1", "1")] == net_of[("R2", "2")]
        assert net_of[("R3", "2")] != net_of[("R1", "1")]
        assert _pins_in(parsed, net_of[("R1", "1")]) == {("R1", "1"), ("R2", "2")}
        assert _pins_in(parsed, net_of[("R3", "2")]) == {("R3", "2")}

    def test_crossing_wires_with_dot_are_one_net(self):
        """A horizontal and a vertical wire cross mid-segment under the dot;
        all four pins must land on one net, and the junction coordinate must
        resolve to it in point_to_net."""
        parsed = SchematicParser(JUNCTION_CROSS_FIXTURE).parse()
        net_of = _net_of(parsed)
        net = net_of[("R1", "2")]
        assert net_of[("R2", "2")] == net == net_of[("R3", "2")] == net_of[("R4", "1")]
        assert _pins_in(parsed, net) == {("R1", "2"), ("R2", "2"), ("R3", "2"), ("R4", "1")}
        assert parsed["point_to_net"][(120.0, 100.0)] == net

    def test_crossing_wires_without_dot_are_two_nets(self, tmp_path):
        """Without the dot each wire keeps its own two pins; a geometric
        crossing alone must not merge them."""
        parsed = _parse_without_junctions(JUNCTION_CROSS_FIXTURE, tmp_path)
        net_of = _net_of(parsed)
        assert net_of[("R1", "2")] == net_of[("R2", "2")]
        assert net_of[("R3", "2")] == net_of[("R4", "1")]
        assert net_of[("R1", "2")] != net_of[("R3", "2")]
        assert _pins_in(parsed, net_of[("R1", "2")]) == {("R1", "2"), ("R2", "2")}
        assert _pins_in(parsed, net_of[("R3", "2")]) == {("R3", "2"), ("R4", "1")}

    def test_dot_on_a_single_wire_changes_no_net(self, tmp_path):
        """A dot touching only one wire is a no-op for net membership; it
        only contributes its own coordinate to point_to_net."""
        with_dot = SchematicParser(JUNCTION_SINGLE_WIRE_FIXTURE).parse()
        without_dot = _parse_without_junctions(JUNCTION_SINGLE_WIRE_FIXTURE, tmp_path)
        assert with_dot["nets"] == without_dot["nets"]
        net_of = _net_of(with_dot)
        assert with_dot["point_to_net"][(110.0, 100.0)] == net_of[("R1", "1")]

    def test_four_way_junction_unions_every_wire_at_the_point(self):
        """Two wires crossing mid-segment plus two diagonal stubs all meet
        under one dot; every wire's pin must land on the single shared net.
        (The stubs end on the dot, so this alone cannot tell an all-hits
        union from a first-two one — see the three-mid test below.)"""
        parsed = SchematicParser(JUNCTION_FOUR_WAY_FIXTURE).parse()
        net_of = _net_of(parsed)
        net = net_of[("R1", "1")]
        assert _pins_in(parsed, net) == {
            ("R1", "1"),
            ("R2", "2"),
            ("R3", "2"),
            ("R4", "1"),
            ("R5", "1"),
            ("R6", "1"),
        }
        assert sum(1 for pins in parsed["nets"].values() if len(pins) > 1) == 1

    def test_four_way_without_dot_is_three_nets(self, tmp_path):
        """Without the dot the crossing pair, the other crossing pair and
        the stub pair stay apart; only the shared wire endpoint joins the
        two stubs (Step 1)."""
        parsed = _parse_without_junctions(JUNCTION_FOUR_WAY_FIXTURE, tmp_path)
        net_of = _net_of(parsed)
        assert _pins_in(parsed, net_of[("R1", "1")]) == {("R1", "1"), ("R2", "2")}
        assert _pins_in(parsed, net_of[("R3", "2")]) == {("R3", "2"), ("R4", "1")}
        assert _pins_in(parsed, net_of[("R5", "1")]) == {("R5", "1"), ("R6", "1")}
        assert len({net_of[("R1", "1")], net_of[("R3", "2")], net_of[("R5", "1")]}) == 3

    def test_collinear_endpoint_wires_stay_connected_with_or_without_dot(self, tmp_path):
        """Two collinear wires sharing an endpoint are one net via the wire
        end union; adding or removing a dot there must not change that."""
        with_dot = SchematicParser(JUNCTION_COLLINEAR_FIXTURE).parse()
        without_dot = _parse_without_junctions(JUNCTION_COLLINEAR_FIXTURE, tmp_path)
        for parsed in (with_dot, without_dot):
            net_of = _net_of(parsed)
            assert net_of[("R1", "1")] == net_of[("R2", "2")]
            assert _pins_in(parsed, net_of[("R1", "1")]) == {("R1", "1"), ("R2", "2")}

    def test_third_wire_through_the_point_is_unioned_too(self):
        """The diagonal wire crosses the dot only internally — neither end is
        at the junction — so an implementation that unions just the first
        two hits drops it. Three wires hit (2 + 2 + 1 pins)."""
        parsed = SchematicParser(JUNCTION_THREE_MID_FIXTURE).parse()
        junction_xy = (parsed["junctions"][0]["x"], parsed["junctions"][0]["y"])
        assert len(parsed["wires"]) == 3
        for wire in parsed["wires"]:
            assert (wire["start"]["x"], wire["start"]["y"]) != junction_xy
            assert (wire["end"]["x"], wire["end"]["y"]) != junction_xy
        net = _net_of(parsed)[("R1", "1")]
        assert _pins_in(parsed, net) == {
            ("R1", "1"),
            ("R2", "2"),
            ("R3", "2"),
            ("R4", "1"),
            ("R5", "1"),
        }

    def test_off_grid_junction_coordinate_is_rounded(self, tmp_path):
        """The dot sits 0.00004 mm off the wires; at the parser's ROUND=4 it
        is the same point as the on-grid crossing, so it must merge the same
        way and be queryable at the rounded coordinate."""
        with open(JUNCTION_CROSS_FIXTURE, encoding="utf-8") as fh:
            text = fh.read()
        off_grid = text.replace("(junction (at 120.0 100.0)", "(junction (at 120.00004 100.0)")
        assert off_grid != text
        path = tmp_path / "junction_off_grid.kicad_sch"
        path.write_text(off_grid, encoding="utf-8")
        parsed = SchematicParser(str(path)).parse()
        net = _net_of(parsed)[("R1", "2")]
        assert _pins_in(parsed, net) == {("R1", "2"), ("R2", "2"), ("R3", "2"), ("R4", "1")}
        assert parsed["point_to_net"][(120.0, 100.0)] == net

    def test_dot_on_a_bus_merges_nothing(self, tmp_path):
        """Buses are outside netlist connectivity: a dot that only touches
        bus segments must leave nets and the point table untouched, even
        though the bus runs through it and the bus ends carry pins."""
        with_dot = SchematicParser(JUNCTION_ON_BUS_FIXTURE).parse()
        without_dot = _parse_without_junctions(JUNCTION_ON_BUS_FIXTURE, tmp_path)
        assert with_dot["buses"] and with_dot["wires"] == []
        assert with_dot["nets"] == without_dot["nets"]
        assert with_dot["point_to_net"] == without_dot["point_to_net"]
        assert (120.0, 100.0) not in with_dot["point_to_net"]
        net_of = _net_of(with_dot)
        assert _pins_in(with_dot, net_of[("R1", "1")]) == {("R1", "1")}
        assert _pins_in(with_dot, net_of[("R2", "2")]) == {("R2", "2")}

    def test_netlist_output_keeps_junctions_out_of_nets(self):
        """Connectivity may use dots, but the netlist shape is unchanged:
        ``junctions`` stays the parsed element list and no net is named
        after a junction."""
        parsed = SchematicParser(JUNCTION_T_FIXTURE).parse()
        assert parsed["junctions"] == [{"x": 120.0, "y": 100.0}]
        for pins in parsed["nets"].values():
            assert all(set(pin) == {"component", "pin"} for pin in pins)


class TestNetlistPinDirection:
    """Tests that every pin dict produced by SchematicParser contains a valid 'direction' field."""

    def test_pin_direction_key_present(self, parsed):
        """Every pin dict must contain the 'direction' key."""
        pins = _all_pins(parsed)
        assert pins, "Fixture produced no pins – check fixture path"
        for pin in pins:
            assert "direction" in pin, f"Pin {pin} is missing the 'direction' key"

    def test_pin_direction_is_valid_string(self, parsed):
        """The 'direction' value must be one of 'right', 'down', 'left', 'up'."""
        valid = {"right", "down", "left", "up"}
        for pin in _all_pins(parsed):
            assert pin["direction"] in valid, (
                f"pin['direction']={pin['direction']!r} is not a valid direction string"
            )

    def test_r1_has_two_pins_with_direction(self, parsed):
        """R1 (R_Small) has exactly 2 pins; both must carry a 'direction' key."""
        r1 = parsed["components"].get("R1")
        assert r1 is not None, "R1 not found in parsed components"
        pins = _pins_of(r1)
        assert len(pins) == 2, f"Expected 2 pins for R1, got {len(pins)}"
        for pin in pins:
            assert "direction" in pin

    def test_c1_has_two_pins_with_direction(self, parsed):
        """C1 (capacitor) has exactly 2 pins; both must carry a 'direction' key."""
        c1 = parsed["components"].get("C1")
        assert c1 is not None, "C1 not found in parsed components"
        pins = _pins_of(c1)
        assert len(pins) == 2, f"Expected 2 pins for C1, got {len(pins)}"
        for pin in pins:
            assert "direction" in pin

    def test_r1_pin_directions_exact(self, parsed):
        """R1 (Device:R_Small, rotation=0) must have pin 1 pointing up and pin 2 pointing down.

        Stub angles (lib) 270°/90° → exit (stub+180): 90° → 'up', 270° → 'down'.
        """
        r1 = parsed["components"].get("R1")
        assert r1 is not None, "R1 not found in parsed components"
        by_num = {pin["num"]: pin for pin in _pins_of(r1)}
        assert by_num["1"]["direction"] == "up", (
            f"R1 pin 1 direction expected 'up', got {by_num['1']['direction']!r}"
        )
        assert by_num["2"]["direction"] == "down", (
            f"R1 pin 2 direction expected 'down', got {by_num['2']['direction']!r}"
        )

    def test_c1_pin_directions_exact(self, parsed):
        """C1 (Device:C, rotation=0) must have pin 1 pointing up and pin 2 pointing down.

        Stub angles (lib) 270°/90° → exit (stub+180): 90° → 'up', 270° → 'down'.
        """
        c1 = parsed["components"].get("C1")
        assert c1 is not None, "C1 not found in parsed components"
        by_num = {pin["num"]: pin for pin in _pins_of(c1)}
        assert by_num["1"]["direction"] == "up", (
            f"C1 pin 1 direction expected 'up', got {by_num['1']['direction']!r}"
        )
        assert by_num["2"]["direction"] == "down", (
            f"C1 pin 2 direction expected 'down', got {by_num['2']['direction']!r}"
        )

    def test_pins_have_diverse_directions(self, parsed):
        """The fixture must produce at least two distinct pin directions, none equal to 'right'.

        All components in the fixture are placed at rotation=0.  For R_Small and
        Device:C the physical pin directions are 'up' and 'down', so no pin should
        ever produce direction 'right'.
        """
        directions = {pin["direction"] for pin in _all_pins(parsed)}
        assert len(directions) >= 2, (
            f"Expected at least 2 distinct pin directions in fixture, got {directions!r}"
        )
        assert "right" not in directions, (
            f"No pin in the fixture should have direction 'right' (all components at rotation=0 "
            f"with up/down pin directions), but got directions {directions!r}"
        )
