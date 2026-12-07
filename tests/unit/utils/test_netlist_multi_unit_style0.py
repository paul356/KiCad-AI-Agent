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

from collections import defaultdict
import contextlib
import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import sexpdata
from sexpdata import Symbol

from kcaa.utils.kicad_cli import find_kicad_cli
from kcaa.utils.netlist_parser import SchematicParser, extract_netlist, net_name_leaf
from kcaa.utils.skip_helpers import _lib_declares_demorgan, _lib_unit_pins

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURE_DIR / "multi_unit_style0.kicad_sch"
GOLDEN = FIXTURE_DIR / "multi_unit_style0.netlist"
KICAD_SYMBOL_DIR = (
    Path(os.environ.get("KICAD_APP_PATH", "")) / "share/kicad/symbols/74xx.kicad_symdir"
)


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


def _golden_net_payload(
    nets: dict[str, set[tuple[str, str]]], sheet_prefix: str = ""
) -> dict[str, list[dict[str, str]]]:
    """Render golden nets in the shape ``SchematicParser.apply_nets()`` takes.

    ``sheet_prefix`` models KiCad's sheet-path prefix (``/COM_A``) so
    callers can prove ``net_name_leaf()`` normalises both spellings to one
    name.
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
    map to several points (``U1`` pin 1 sits at both U1 units' anchors).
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

    @pytest.mark.parametrize("sheet_prefix", ["", "/"], ids=["leaf", "sheet-prefixed"])
    def test_golden_nets_match_pin_geometry_without_cli(self, sheet_prefix):
        """Committed golden nets must land on the per-unit pin tips.

        No ``kicad-cli`` involved: the golden is the export's source of
        truth, ``apply_nets()`` installs it, and ``point_to_net`` is derived
        from ``parse_geometry()``.  Every pin placement is registered as its
        own point.  A pin with one golden net must name that net at its tip;
        the shared unit-0 pin ``U1`` pin 1 is placed twice and must name
        ``COM_A`` at one anchor and ``COM_B`` at the other, which a collapsed
        ``(ref, pin)`` lookup cannot do.  Wired tips must also be the exact
        wire endpoints KiCad drew, so a moved anchor fails even though the
        pin's export membership would not change.  ``sheet_prefix`` proves
        the comparison is stable before and after ``net_name_leaf()``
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
        assert len(golden_nets) == 11

        expected: dict[tuple[str, str], set[str]] = defaultdict(set)
        for net, members in golden_nets.items():
            for member in members:
                expected[member].add(net)

        positions = _pin_world_positions(geometry)
        endpoints = _wire_endpoints(geometry)

        # One (ref, pin), two placements, two nets: each tip must resolve to
        # the net of the wire/label drawn at that placement.
        shared_points: dict[tuple[str, str], dict[tuple[float, float], str]] = {
            ("U1", "1"): {
                (100.0, 107.62): "COM_A",
                (150.0, 107.62): "COM_B",
            },
        }
        for member, points_by_net in shared_points.items():
            points = positions[member]
            assert points == set(points_by_net), (
                f"{member} tips {sorted(points)}, expected {sorted(points_by_net)}"
            )
            for point, expected_net in sorted(points_by_net.items()):
                assert point in parsed["point_to_net"], (
                    f"{member} tip {point} missing from point_to_net"
                )
                resolved = net_name_leaf(parsed["point_to_net"][point])
                assert resolved == expected_net, (
                    f"{member} at {point} resolves to {resolved!r}, expected {expected_net!r}"
                )
                assert point in endpoints, (
                    f"{member} at {point} resolves to {resolved!r} but is not on a wire endpoint"
                )

        for member, nets in expected.items():
            if member in shared_points:
                continue
            assert member in positions, f"{member} has no pin geometry"
            assert len(nets) == 1, f"{member} has several nets but no per-point map"
            expected_net = next(iter(nets))
            points = positions[member]
            assert points <= set(parsed["point_to_net"]), (
                f"{member} tips {sorted(points)} missing from point_to_net: "
                f"{sorted(points - set(parsed['point_to_net']))}"
            )
            for point in sorted(points):
                resolved = net_name_leaf(parsed["point_to_net"][point])
                assert resolved == expected_net, (
                    f"{member} at {point} resolves to {resolved!r}, expected {expected_net!r}"
                )
                if not expected_net.startswith("unconnected-"):
                    assert point in endpoints, (
                        f"{member} at {point} resolves to {resolved!r} "
                        "but is not on a wire endpoint"
                    )

    def test_shared_pin_placement_mid_wire_joins_its_group(self, tmp_path):
        """Every placement of a shared unit-0 pin must enter the union-find set.

        The golden fixture wires both ``U1`` pin 1 placements at their tips,
        so the tip is a wire endpoint either way.  This copy moves the unit-1
        wire's lower end away from the tip, leaving the pin mid-wire: only
        registering every placement (rather than last-wins per ``(ref, pin)``)
        puts that coordinate in ``point_to_net`` and joins it to ``COM_A``.
        """
        source = FIXTURE.read_text(encoding="utf-8")
        wire = "(xy 100 107.62) (xy 100 110.49)"
        assert wire in source
        path = tmp_path / FIXTURE.name
        path.write_text(source.replace(wire, "(xy 100 105) (xy 100 110.49)"), encoding="utf-8")

        parser = SchematicParser(str(path))
        with contextlib.redirect_stdout(io.StringIO()):
            parser.parse_geometry()
            parser.apply_nets(_golden_net_payload(_golden_nets(GOLDEN)))
            parsed = parser.to_dict()

        assert (100.0, 107.62) in parsed["point_to_net"], "mid-wire placement was not registered"
        assert net_name_leaf(parsed["point_to_net"][(100.0, 107.62)]) == "COM_A"
        assert net_name_leaf(parsed["point_to_net"][(150.0, 107.62)]) == "COM_B"


def _load_official_lib(name: str, drop_declaration: bool = False):
    """Feed a real official library symbol to ``_lib_unit_pins``.

    ``skip`` has no public library-file loader, so the symbol node is read
    with ``sexpdata`` and wrapped in skip's own ``ParsedValue``/``LibSymbol``
    (the same classes the schematic loader uses).  The KaTeX-level tables
    are not needed because only ``.symbol`` / ``.pin`` / ``.body_styles``
    are exercised.
    """
    path = KICAD_SYMBOL_DIR / f"{name}.kicad_sym"
    if not path.is_file():
        pytest.skip(f"KiCad symbol {name} not installed (KICAD_APP_PATH)")
    tree = sexpdata.loads(path.read_text(encoding="utf-8"))
    index = next(i for i, node in enumerate(tree) if _tag(node) == "symbol" and node[1] == name)
    node = tree[index]
    if drop_declaration:
        node[:] = [child for child in node if _tag(child) != "body_styles"]

    from skip.eeschema.lib_symbol import LibSymbol
    from skip.sexp.parser import ParsedValue

    with contextlib.redirect_stdout(io.StringIO()):
        return LibSymbol(ParsedValue(tree, node, [index], None))


def _stub_lib(declaration):
    """Minimal lib symbol for the unit-0 / unit-1 style-0 / style-1 / style-2 grid."""

    def pin(number):
        return SimpleNamespace(number=SimpleNamespace(value=number))

    subs = [
        SimpleNamespace(value="X_0_0", pin=[pin("1")]),
        SimpleNamespace(value="X_1_0", pin=[pin("8")]),
        SimpleNamespace(value="X_1_1", pin=[pin("2")]),
        SimpleNamespace(value="X_1_2", pin=[pin("6")]),
    ]
    body_styles = SimpleNamespace(value=declaration) if declaration is not None else None
    return SimpleNamespace(symbol=subs, body_styles=body_styles)


class TestDemorganDeclaration:
    @pytest.mark.parametrize(
        "declaration",
        ["demorgan", ["demorgan"], ["other", "demorgan"], ["demorgan", "alt"]],
    )
    def test_declared_forms_enable_style2(self, declaration):
        lib = _stub_lib(declaration)
        assert _lib_declares_demorgan(lib)
        assert {p.number.value for p in _lib_unit_pins(lib, 1, 2)} == {"1", "6", "8"}

    @pytest.mark.parametrize(
        "declaration",
        [None, "other", "DEMORGAN", "Demorgan", ["other", "DEMORGAN"]],
    )
    def test_undeclared_drops_style2(self, declaration):
        # Single-token DEMORGAN/Demorgan are undeclared, matching the CLI
        # measurement.  ["other", "DEMORGAN"] exercises the implementation
        # rule only: no lowercase "demorgan" token -> undeclared; it is not
        # claimed CLI-equivalent (the CLI accepts some hand-edited
        # multi-token forms).  Quoted forms are normalised by skip; see
        # docs/skip_library_notes.md §7.
        lib = _stub_lib(declaration)
        assert not _lib_declares_demorgan(lib)
        assert {p.number.value for p in _lib_unit_pins(lib, 1, 2)} == {"1", "8"}

    @pytest.mark.parametrize("name", ["74LS00", "74LS132"])
    def test_official_demorgan_symbols_select_style2(self, name):
        lib = _load_official_lib(name)
        assert _lib_declares_demorgan(lib)
        style1 = _lib_unit_pins(lib, 1, 1)
        style2 = _lib_unit_pins(lib, 1, 2)
        assert style2
        assert {p.number.value for p in style2} == {p.number.value for p in style1}

    def test_official_symbol_without_declaration_drops_style2(self):
        lib = _load_official_lib("74LS00", drop_declaration=True)
        assert not _lib_declares_demorgan(lib)
        assert _lib_unit_pins(lib, 1, 2) == []


class TestUnrecognisedDemorganFixture:
    @pytest.mark.parametrize(
        "replacement",
        ["", "\t\t\t(body_styles DEMORGAN)\n"],
        ids=["removed", "uppercase-token"],
    )
    @pytest.mark.requires_kicad
    def test_parser_matches_kicad_cli_when_declaration_not_recognised(self, tmp_path, replacement):
        """Removed or uppercase tokens must match kicad-cli 10.0.6.

        CLI measurement for both variants: 9 nets, unit 1 style 2 keeps only
        ``/COM_C`` (unit-0 pin 1) and ``/VCC_B`` (unit-1 style-0 pin 8); the
        ``_1_2`` pins 6/7 are ignored.  A quoted spelling is a separate
        known deviation and is not asserted as CLI-equivalent here.
        """
        declaration = "\t\t\t(body_styles demorgan)\n"
        text = FIXTURE.read_text(encoding="utf-8")
        assert declaration in text
        stripped = tmp_path / FIXTURE.name
        stripped.write_text(text.replace(declaration, replacement), encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            parsed = SchematicParser(str(stripped)).parse_geometry()

        assert set(_pins(parsed, "U1", "1")) == {"1", "2", "3", "8"}
        assert set(_pins(parsed, "U1", "2")) == {"1", "4", "5"}
        assert set(_pins(parsed, "U2", "1")) == {"1", "8"}

        if find_kicad_cli() is None:
            pytest.skip("kicad-cli not installed")

        with contextlib.redirect_stdout(io.StringIO()):
            netlist = extract_netlist(str(stripped))

        assert netlist["net_count"] == 9
        nets = {
            net_name_leaf(name): {(pin["component"], pin["pin"]) for pin in pins}
            for name, pins in netlist["nets"].items()
        }
        assert nets["COM_C"] == {("U2", "1")}
        assert nets["VCC_B"] == {("U2", "8")}
