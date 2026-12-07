"""
Unit tests for kcaa/utils/pcb_sexp_utils.py and
kcaa/utils/pcb_footprint_utils.py.

These modules are pure helpers (no FastMCP dependency) so they can be
imported and tested without the mcp.tool() decoration pattern.
"""

from decimal import Decimal
import os
import shutil

import numpy as np
import pytest
import sexpdata

from kcaa.utils.pcb_footprint_utils import (
    LAYER_FLIP_MAP,
    _fp_property_is_hidden,
    find_footprint,
    flip_fp_geometry,
    flip_fp_layers,
    get_fp_at,
    get_fp_layer,
    get_fp_property,
    set_fp_at,
    set_fp_property,
    upsert_fp_property,
)
from kcaa.utils.pcb_sexp_utils import _serialize, load_pcb, save_pcb
from kcaa.utils.sexp_utils import normalize_number

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
BOARD_FIXTURE = os.path.join(FIXTURE_DIR, "test_board.kicad_pcb")


# ---------------------------------------------------------------------------
# pcb_sexp_utils
# ---------------------------------------------------------------------------


class TestLoadPcb:
    def test_loads_fixture(self):
        data = load_pcb(BOARD_FIXTURE)
        assert isinstance(data, list)
        assert str(data[0]) == "kicad_pcb"

    def test_raises_on_missing_file(self):
        with pytest.raises(FileNotFoundError):
            load_pcb("/nonexistent/path.kicad_pcb")

    def test_raises_on_invalid_sexp(self, tmp_path):
        bad = tmp_path / "bad.kicad_pcb"
        bad.write_text("((unclosed")
        with pytest.raises(ValueError, match="Failed to parse"):
            load_pcb(str(bad))


class TestSavePcb:
    def test_creates_backup_and_writes(self, tmp_path):
        src = tmp_path / "board.kicad_pcb"
        shutil.copy(BOARD_FIXTURE, src)
        data = load_pcb(str(src))
        bak = save_pcb(str(src), data)
        assert bak == str(src) + ".bak"
        assert os.path.isfile(bak)
        # Written file must parse back correctly
        data2 = load_pcb(str(src))
        assert str(data2[0]) == "kicad_pcb"

    def test_backup_preserves_original_content(self, tmp_path):
        src = tmp_path / "board.kicad_pcb"
        shutil.copy(BOARD_FIXTURE, src)
        original = src.read_text()
        data = load_pcb(str(src))
        save_pcb(str(src), data)
        bak_content = (tmp_path / "board.kicad_pcb.bak").read_text()
        assert bak_content == original

    def test_round_trip_preserves_footprint_count(self, tmp_path):
        src = tmp_path / "board.kicad_pcb"
        shutil.copy(BOARD_FIXTURE, src)
        data = load_pcb(str(src))
        save_pcb(str(src), data)
        data2 = load_pcb(str(src))
        fps1 = [i for i in data if isinstance(i, list) and str(i[0]) == "footprint"]
        fps2 = [i for i in data2 if isinstance(i, list) and str(i[0]) == "footprint"]
        assert len(fps1) == len(fps2) == 3


class TestSerialize:
    def test_footprint_on_own_line(self):
        data = load_pcb(BOARD_FIXTURE)
        text = _serialize(data)
        assert "\n(footprint" in text

    def test_net_on_own_line(self):
        data = load_pcb(BOARD_FIXTURE)
        text = _serialize(data)
        assert "\n(net" in text


# ---------------------------------------------------------------------------
# pcb_footprint_utils
# ---------------------------------------------------------------------------


class TestFindFootprint:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_finds_r1(self):
        fp = find_footprint(self.data, "R1")
        assert fp is not None
        assert str(fp[0]) == "footprint"

    def test_finds_c1(self):
        fp = find_footprint(self.data, "C1")
        assert fp is not None

    def test_raises_on_missing(self):
        with pytest.raises(KeyError, match="U99"):
            find_footprint(self.data, "U99")


class TestGetFpAt:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_r1_position(self):
        fp = find_footprint(self.data, "R1")
        x, y, rot = get_fp_at(fp)
        assert x == pytest.approx(10.0)
        assert y == pytest.approx(20.0)
        assert rot == pytest.approx(0.0)

    def test_c1_rotation(self):
        fp = find_footprint(self.data, "C1")
        _, _, rot = get_fp_at(fp)
        assert rot == pytest.approx(90.0)


def _at_angle(node: list) -> float:
    """Return the rotation of *node*'s ``at`` entry (0 when omitted)."""
    for sub in node:
        if isinstance(sub, list) and len(sub) >= 3 and str(sub[0]) == "at":
            return float(sub[3]) if len(sub) > 3 else 0.0
    raise AssertionError("node has no at entry")


class TestSetFpAt:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_updates_position(self):
        fp = find_footprint(self.data, "R1")
        set_fp_at(fp, 55.5, 66.6, 45.0)
        x, y, rot = get_fp_at(fp)
        assert x == pytest.approx(55.5)
        assert y == pytest.approx(66.6)
        assert rot == pytest.approx(45.0)

    @pytest.mark.parametrize(
        ("rotation", "text_angle", "description_angle", "pad_angle"),
        [
            (0, 270, 0, 270),
            (45, 315, 45, 315),
            (90, 0, 90, 0),
            (200, 110, 200, 110),
            (300, 210, 300, 210),
        ],
    )
    def test_rotation_propagates_plus_delta_to_text_and_pads(
        self, rotation, text_angle, description_angle, pad_angle
    ):
        """pcbnew SetOrientationDegrees advances text and pad angles the same way.

        C1 starts at 90° with Reference/Value/Datasheet at 0, Description at
        90, and pads at 0; rotating to the target angle moves every child by
        +delta.
        """
        fp = find_footprint(self.data, "C1")
        set_fp_at(fp, 20.0, 30.0, rotation)

        for name in ("Reference", "Value", "Datasheet"):
            assert _at_angle(_property_node(fp, name)) == text_angle
        assert _at_angle(_property_node(fp, "Description")) == description_angle
        pads = [
            sub for sub in fp if isinstance(sub, list) and len(sub) > 0 and str(sub[0]) == "pad"
        ]
        assert [_at_angle(pad) for pad in pads] == [pad_angle, pad_angle]


class TestSetFpAtNodeOrder:
    """The footprint-level ``at`` must precede every pad.

    KiCad parses a footprint's children in file order and pads carry
    absolute board-space rotation.  An ``at`` appended after the pads (as
    older code did when the library node had none) makes KiCad apply the
    footprint rotation to each pad a second time.
    """

    MOD_FIXTURE = os.path.join(FIXTURE_DIR, "TestRes.kicad_mod")

    @staticmethod
    def _mod_node() -> list:
        with open(TestSetFpAtNodeOrder.MOD_FIXTURE, encoding="utf-8") as fh:
            return sexpdata.loads(fh.read())

    @staticmethod
    def _child_keys(node: list) -> list[str]:
        return [str(sub[0]) for sub in node if isinstance(sub, list) and sub]

    @staticmethod
    def _pads(node: list) -> list[list]:
        return [sub for sub in node if isinstance(sub, list) and str(sub[0]) == "pad"]

    @staticmethod
    def _pad_rotation(pad: list) -> float:
        for sub in pad:
            if isinstance(sub, list) and str(sub[0]) == "at":
                return float(sub[3]) if len(sub) > 3 else 0.0
        raise AssertionError("pad has no (at ...) node")

    def test_set_fp_at_new_node_precedes_first_pad(self):
        fp = self._mod_node()
        set_fp_at(fp, 5.0, 20.0, 90.0)

        keys = self._child_keys(fp)
        assert keys.index("at") > keys.index("layer")
        if "uuid" in keys:
            assert keys.index("at") > keys.index("uuid")
        assert keys.index("at") < keys.index("pad")
        # The serialized node — what KiCad actually reads — carries the same
        # order.
        text = sexpdata.dumps(fp)
        assert text.index("(at 5.0 20.0 90.0)") < text.index('(pad "1"')

    def test_set_fp_at_new_node_lands_after_uuid_header(self):
        fp = [
            sexpdata.Symbol("footprint"),
            "Test:U",
            [sexpdata.Symbol("layer"), "F.Cu"],
            [sexpdata.Symbol("uuid"), "12345678-1234-1234-1234-123456789abc"],
            [
                sexpdata.Symbol("pad"),
                "1",
                sexpdata.Symbol("smd"),
                sexpdata.Symbol("rect"),
                [sexpdata.Symbol("at"), -0.5, 0.0],
                [sexpdata.Symbol("size"), 0.5, 0.5],
                [sexpdata.Symbol("layers"), "F.Cu", "F.Paste", "F.Mask"],
            ],
        ]

        set_fp_at(fp, 5.0, 20.0, 90.0)

        keys = self._child_keys(fp)
        assert keys == ["layer", "uuid", "at", "pad"]

    def test_set_fp_at_pad_rotation_applied_once(self):
        fp = self._mod_node()
        set_fp_at(fp, 5.0, 20.0, 90.0)

        pads = self._pads(fp)
        assert [self._pad_rotation(pad) for pad in pads] == [90.0, 90.0]
        assert sum(1 for sub in fp if isinstance(sub, list) and str(sub[0]) == "at") == 1

    def test_set_fp_at_relocates_misplaced_node_without_rerotating(self):
        # Board written by the old code: pads already carry the absolute
        # board-space angle, and the footprint `at` sits after the pads.
        fp = self._mod_node()
        for pad in self._pads(fp):
            for sub in pad:
                if isinstance(sub, list) and str(sub[0]) == "at":
                    sub.append(90.0)
        fp.append([sexpdata.Symbol("at"), 5.0, 20.0, 90.0])

        set_fp_at(fp, 5.0, 20.0, 90.0)  # same rotation, so delta is zero

        keys = self._child_keys(fp)
        assert keys.count("at") == 1
        assert keys.index("at") > keys.index("layer")
        if "uuid" in keys:
            assert keys.index("at") > keys.index("uuid")
        assert keys.index("at") < keys.index("pad")
        assert [self._pad_rotation(pad) for pad in self._pads(fp)] == [90.0, 90.0]

    def test_set_fp_at_is_idempotent(self):
        fp = self._mod_node()
        set_fp_at(fp, 5.0, 20.0, 90.0)
        snapshot = sexpdata.dumps(fp)
        set_fp_at(fp, 5.0, 20.0, 90.0)
        assert sexpdata.dumps(fp) == snapshot


class TestGetFpProperty:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_get_reference(self):
        fp = find_footprint(self.data, "R1")
        assert get_fp_property(fp, "Reference") == "R1"

    def test_get_value(self):
        fp = find_footprint(self.data, "R1")
        assert get_fp_property(fp, "Value") == "10k"

    def test_missing_property_returns_none(self):
        fp = find_footprint(self.data, "R1")
        assert get_fp_property(fp, "NonExistent") is None


class TestSetFpProperty:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_updates_value(self):
        fp = find_footprint(self.data, "R1")
        result = set_fp_property(fp, "Value", "22k")
        assert result is True
        assert get_fp_property(fp, "Value") == "22k"

    def test_returns_false_for_missing(self):
        fp = find_footprint(self.data, "R1")
        assert set_fp_property(fp, "NoSuchProp", "x") is False


def _property_node(fp: list, name: str) -> list | None:
    """Return the ``property`` child node named *name* inside *fp*, or None."""
    for sub in fp:
        if isinstance(sub, list) and len(sub) >= 3 and str(sub[0]) == "property":
            prop_name = sub[1] if isinstance(sub[1], str) else str(sub[1])
            if prop_name == name:
                return sub
    return None


class TestUpsertFpProperty:
    """Hidden-marker behavior of upsert_fp_property.

    The ``hidden`` flag is the internal-metadata channel: only agent-internal
    properties (placement_group) may use it; the shared callers with the
    default ``hidden=False`` (Reference designator) must keep the exact
    visibility they had before.
    """

    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)
        self.fp = find_footprint(self.data, "R1")

    def test_creates_hidden_node_with_hide_marker(self):
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        node = _property_node(self.fp, "placement_group")
        assert node is not None
        assert _fp_property_is_hidden(node) is True
        # KiCad 10 canonical hidden shape: node-level (hide yes), a direct
        # child of the property node.
        assert _serialize([self.fp]).find('(property "placement_group" "usb_c" (hide yes))') != -1

    def test_creates_visible_node_without_hide_marker(self):
        upsert_fp_property(self.fp, "placement_group", "usb_c")
        node = _property_node(self.fp, "placement_group")
        assert node is not None
        assert get_fp_property(self.fp, "placement_group") == "usb_c"
        assert _fp_property_is_hidden(node) is False
        assert all(not (isinstance(s, list) and s and str(s[0]) == "effects") for s in node[3:])

    def test_update_preserves_hide_marker(self):
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        upsert_fp_property(self.fp, "placement_group", "power", hidden=True)
        node = _property_node(self.fp, "placement_group")
        assert get_fp_property(self.fp, "placement_group") == "power"
        assert _fp_property_is_hidden(node) is True
        markers = [s for s in node[3:] if isinstance(s, list) and s and str(s[0]) == "hide"]
        assert len(markers) == 1

    def test_heal_adds_node_level_marker_after_at_and_layer(self):
        """Healing an existing node places (hide yes) after at/layer, before
        the trailing effects block — the order KiCad 10 writes."""
        upsert_fp_property(self.fp, "placement_group", "usb_c")
        node = _property_node(self.fp, "placement_group")
        node.append([sexpdata.Symbol("at"), -1.5, 2.0])
        node.append([sexpdata.Symbol("layer"), "F.Fab"])
        node.append(
            [
                sexpdata.Symbol("effects"),
                [sexpdata.Symbol("font"), [sexpdata.Symbol("size"), 1.27, 1.27]],
            ]
        )
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        assert _fp_property_is_hidden(node) is True
        keys = [str(s[0]) for s in node[3:] if isinstance(s, list) and s]
        assert keys[:3] == ["at", "layer", "hide"]
        assert "effects" in keys[3:]

    def test_heal_places_hide_yes_after_stray_hide_no(self):
        """A stale hand-written `(hide no)` must not shadow the healed marker.

        KiCad applies hide tokens sequentially — last one wins — so the new
        `(hide yes)` must be ordered after an existing `(hide no)`.  Without
        the order hardening this produced `(hide yes) (hide no)` (visible in
        KiCad while reported hidden) when at/layer preceded the stray token.
        """
        upsert_fp_property(self.fp, "placement_group", "usb_c")
        node = _property_node(self.fp, "placement_group")
        node.append([sexpdata.Symbol("at"), 0.0, 0.0])
        node.append([sexpdata.Symbol("layer"), "F.Fab"])
        node.append([sexpdata.Symbol("hide"), sexpdata.Symbol("no")])
        node.append([sexpdata.Symbol("uuid"), "7a3db89d-8dcf-4bd0-808e-2abe95a3086d"])
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        assert _fp_property_is_hidden(node) is True
        assert (
            _serialize([self.fp]).find(
                '(property "placement_group" "usb_c" (at 0.0 0.0) (layer "F.Fab") '
                '(hide no) (hide yes) (uuid "7a3db89d-8dcf-4bd0-808e-2abe95a3086d"))'
            )
            != -1
        )

    @pytest.mark.parametrize(
        "extra_children",
        [
            # (hide no) inside the canonical segment.
            (
                [sexpdata.Symbol("at"), 0.0, 0.0],
                [sexpdata.Symbol("layer"), "F.Fab"],
                [sexpdata.Symbol("hide"), sexpdata.Symbol("no")],
                [sexpdata.Symbol("uuid"), "7a3db89d-8dcf-4bd0-808e-2abe95a3086d"],
                [sexpdata.Symbol("effects"), [sexpdata.Symbol("font"), 1.0]],
            ),
            # (hide no) between uuid and effects — past the walk break point.
            (
                [sexpdata.Symbol("at"), 0.0, 0.0],
                [sexpdata.Symbol("layer"), "F.Fab"],
                [sexpdata.Symbol("uuid"), "7a3db89d-8dcf-4bd0-808e-2abe95a3086d"],
                [sexpdata.Symbol("hide"), sexpdata.Symbol("no")],
                [sexpdata.Symbol("effects"), [sexpdata.Symbol("font"), 1.0]],
            ),
            # (hide no) after effects entirely.
            (
                [sexpdata.Symbol("at"), 0.0, 0.0],
                [sexpdata.Symbol("layer"), "F.Fab"],
                [sexpdata.Symbol("uuid"), "7a3db89d-8dcf-4bd0-808e-2abe95a3086d"],
                [sexpdata.Symbol("effects"), [sexpdata.Symbol("font"), 1.0]],
                [sexpdata.Symbol("hide"), sexpdata.Symbol("no")],
            ),
        ],
        ids=["before_uuid", "after_uuid", "after_effects"],
    )
    def test_heal_hide_yes_is_always_trailing_hide(self, extra_children):
        """Healing must leave (hide yes) as the LAST hide token in the node,
        wherever a stale (hide no) sits — KiCad's last-token-wins parse."""
        upsert_fp_property(self.fp, "placement_group", "usb_c")
        node = _property_node(self.fp, "placement_group")
        node.extend(extra_children)
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        assert _fp_property_is_hidden(node) is True
        serialized = sexpdata.dumps(node)
        hide_no_at = serialized.find("(hide no)")
        hide_yes_at = serialized.find("(hide yes)")
        # The new marker is ordered after the stale one and is the trailing
        # hide token in the node.
        assert 0 <= hide_no_at < hide_yes_at
        assert "(hide" not in serialized[hide_yes_at + len("(hide yes)") :]

    def test_hidden_upsert_heals_existing_visible_node(self):
        upsert_fp_property(self.fp, "placement_group", "usb_c")
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        node = _property_node(self.fp, "placement_group")
        assert _fp_property_is_hidden(node) is True
        assert _serialize([self.fp]).find('(property "placement_group" "usb_c" (hide yes))') != -1

    def test_default_upsert_leaves_existing_hidden_untouched(self):
        upsert_fp_property(self.fp, "placement_group", "usb_c", hidden=True)
        upsert_fp_property(self.fp, "placement_group", "power")
        node = _property_node(self.fp, "placement_group")
        assert _fp_property_is_hidden(node) is True
        assert get_fp_property(self.fp, "placement_group") == "power"

    def test_reference_default_stays_visible(self):
        """The Reference designator path must never gain a hide marker."""
        node = _property_node(self.fp, "Reference")
        effects_before = sum(
            1 for s in node[3:] if isinstance(s, list) and s and str(s[0]) == "effects"
        )
        upsert_fp_property(self.fp, "Reference", "R1A")
        node = _property_node(self.fp, "Reference")
        assert get_fp_property(self.fp, "Reference") == "R1A"
        assert _fp_property_is_hidden(node) is False
        # KiCad writes an effects block for every field; the upsert must leave
        # it exactly as it found it instead of adding a second one.
        effects_after = sum(
            1 for s in node[3:] if isinstance(s, list) and s and str(s[0]) == "effects"
        )
        assert effects_after == effects_before


class TestFpPropertyHiddenReadCompat:
    """_fp_property_is_hidden must read every hide form KiCad has written.

    Writer output: node-level ``(hide yes)``.  Real boards from older KiCad
    or the previous server may carry ``(effects (hide))`` or bare ``(hide)``
    — all of these are recognized as hidden on input.
    """

    def _prop(self, *children: list) -> list:
        return [sexpdata.Symbol("property"), "placement_group", "g", *children]

    def test_node_level_hide_yes(self):
        assert (
            _fp_property_is_hidden(self._prop([sexpdata.Symbol("hide"), sexpdata.Symbol("yes")]))
            is True
        )

    def test_legacy_hide_inside_effects(self):
        assert (
            _fp_property_is_hidden(
                self._prop([sexpdata.Symbol("effects"), [sexpdata.Symbol("hide")]])
            )
            is True
        )

    def test_legacy_hide_yes_inside_effects(self):
        assert (
            _fp_property_is_hidden(
                self._prop(
                    [
                        sexpdata.Symbol("effects"),
                        [sexpdata.Symbol("hide"), sexpdata.Symbol("yes")],
                    ]
                )
            )
            is True
        )

    def test_legacy_bare_hide_on_node(self):
        assert _fp_property_is_hidden(self._prop([sexpdata.Symbol("hide")])) is True

    def test_no_marker_is_visible(self):
        assert _fp_property_is_hidden(self._prop()) is False

    def test_hide_no_is_visible(self):
        assert (
            _fp_property_is_hidden(self._prop([sexpdata.Symbol("hide"), sexpdata.Symbol("no")]))
            is False
        )


class TestFlipFpLayers:
    def setup_method(self):
        self.data = load_pcb(BOARD_FIXTURE)

    def test_flip_f_to_b(self):
        fp = find_footprint(self.data, "R1")
        assert get_fp_layer(fp) == "F.Cu"
        flip_fp_layers(fp)
        assert get_fp_layer(fp) == "B.Cu"

    def test_flip_b_to_f(self):
        fp = find_footprint(self.data, "J1")
        assert get_fp_layer(fp) == "B.Cu"
        flip_fp_layers(fp)
        assert get_fp_layer(fp) == "F.Cu"

    def test_double_flip_restores_original(self):
        fp = find_footprint(self.data, "R1")
        original = get_fp_layer(fp)
        flip_fp_layers(fp)
        flip_fp_layers(fp)
        assert get_fp_layer(fp) == original

    def test_flips_courtyard_and_adhesive_layer_ids(self):
        """KiCad 10 layer ids: F.CrtYd and F.Adhes (F.Adhesive is a user name)."""
        s = sexpdata.Symbol

        def line(layer):
            return [
                s("fp_line"),
                [s("start"), 0, 0],
                [s("end"), 1, 1],
                [s("layer"), layer],
            ]

        fp = [
            s("footprint"),
            "Layers",
            [s("layer"), "F.Cu"],
            [s("at"), 0, 0],
            line("F.CrtYd"),
            line("F.Adhes"),
            line("F.Adhesive"),
        ]

        flip_fp_layers(fp)

        layers = []
        for child in fp:
            if isinstance(child, list) and str(child[0]) == "fp_line":
                layers.append(
                    next(
                        sub[1] for sub in child if isinstance(sub, list) and str(sub[0]) == "layer"
                    )
                )
        assert layers == ["B.CrtYd", "B.Adhes", "B.Adhesive"]


class TestFlipFpGeometry:
    def test_fp_curve_points_mirrored(self):
        s = sexpdata.Symbol
        fp = [
            s("footprint"),
            "Curve",
            [s("layer"), "F.Cu"],
            [s("at"), 0, 0],
            [
                s("fp_curve"),
                [
                    s("pts"),
                    [s("xy"), 0, 1],
                    [s("xy"), 2, 3],
                    [s("xy"), 4, 5],
                    [s("xy"), 6, 7],
                ],
                [s("layer"), "F.SilkS"],
            ],
        ]

        flip_fp_geometry(fp)

        curve = next(
            child for child in fp if isinstance(child, list) and str(child[0]) == "fp_curve"
        )
        pts = next(sub for sub in curve if isinstance(sub, list) and str(sub[0]) == "pts")
        points = [
            [point[1], point[2]]
            for point in pts
            if isinstance(point, list) and str(point[0]) == "xy"
        ]
        assert points == [[0, -1], [2, -3], [4, -5], [6, -7]]

    def test_fp_text_box_mirrored(self):
        """Real serialized shape: pts + relative angle + effects, no at node."""
        s = sexpdata.Symbol
        fp = [
            s("footprint"),
            "TextBox",
            [s("layer"), "F.Cu"],
            [s("at"), 20, 30, 90],
            [
                s("fp_text_box"),
                "NOTE",
                [
                    s("pts"),
                    [s("xy"), 28, -19],
                    [s("xy"), 30.5, -14.669873],
                    [s("xy"), 27.901924, -13.169873],
                    [s("xy"), 25.401924, -17.5],
                ],
                [s("margins"), 1.0025, 1.0025, 1.0025, 1.0025],
                [s("angle"), -60],
                [s("layer"), "F.SilkS"],
                [s("effects"), [s("font"), [s("size"), 1.27, 1.27]], [s("justify"), s("left")]],
                [s("border"), s("yes")],
                [s("stroke"), [s("width"), 0.1], [s("type"), s("default")]],
                [s("knockout"), s("no")],
            ],
        ]

        flip_fp_geometry(fp)

        box = next(
            child for child in fp if isinstance(child, list) and str(child[0]) == "fp_text_box"
        )
        pts = next(sub for sub in box if isinstance(sub, list) and str(sub[0]) == "pts")
        points = [
            [point[1], point[2]]
            for point in pts
            if isinstance(point, list) and str(point[0]) == "xy"
        ]
        assert points == [
            [28, 19],
            [30.5, 14.669873],
            [27.901924, 13.169873],
            [25.401924, 17.5],
        ]
        angle = next(sub for sub in box if isinstance(sub, list) and str(sub[0]) == "angle")
        assert angle[1] == 240
        effects = next(sub for sub in box if isinstance(sub, list) and str(sub[0]) == "effects")
        justify = next(sub for sub in effects if isinstance(sub, list) and str(sub[0]) == "justify")
        assert [str(word) for word in justify[1:]] == ["left", "mirror"]
        assert "unlocked" not in sexpdata.dumps(box)

    def test_fp_text_box_rotation_keeps_relative_angle(self):
        """A rotate leaves the footprint-relative (angle ...) untouched."""
        s = sexpdata.Symbol
        fp = [
            s("footprint"),
            "TextBox",
            [s("layer"), "F.Cu"],
            [s("at"), 20, 30, 90],
            [
                s("fp_text_box"),
                "NOTE",
                [s("pts"), [s("xy"), 28, -19]],
                [s("angle"), -60],
                [s("layer"), "F.SilkS"],
            ],
        ]

        set_fp_at(fp, 20, 30, 45)

        box = next(
            child for child in fp if isinstance(child, list) and str(child[0]) == "fp_text_box"
        )
        angle = next(sub for sub in box if isinstance(sub, list) and str(sub[0]) == "angle")
        assert angle[1] == -60
        assert not any(isinstance(sub, list) and str(sub[0]) == "at" for sub in box), (
            "text box must not gain an at node"
        )

    def test_zone_geometry_untouched_and_layer_flipped(self):
        """Current documented behaviour, NOT KiCad parity.

        pcbnew mirrors the zone outline about the footprint position
        (measured: (1 2)(5 2)(5 8)(1 8) -> (39 2)(35 2)(35 8)(39 8) for a
        footprint at x=20).  kcaa deliberately keeps the geometry untouched
        and flips only the layer; this test locks in that known limitation.
        """
        s = sexpdata.Symbol
        fp = [
            s("footprint"),
            "Zone",
            [s("layer"), "F.Cu"],
            [s("at"), 10, 20],
            [
                s("zone"),
                [s("net"), 0],
                [s("layer"), "F.Cu"],
                [
                    s("polygon"),
                    [s("pts"), [s("xy"), 1, 2], [s("xy"), 5, 2], [s("xy"), 5, 8]],
                ],
            ],
        ]

        flip_fp_geometry(fp)
        flip_fp_layers(fp)

        zone = next(child for child in fp if isinstance(child, list) and str(child[0]) == "zone")
        layer = next(sub for sub in zone if isinstance(sub, list) and str(sub[0]) == "layer")
        assert layer[1] == "B.Cu"
        polygon = next(sub for sub in zone if isinstance(sub, list) and str(sub[0]) == "polygon")
        pts = next(sub for sub in polygon if isinstance(sub, list) and str(sub[0]) == "pts")
        points = [
            [point[1], point[2]]
            for point in pts
            if isinstance(point, list) and str(point[0]) == "xy"
        ]
        assert points == [[1, 2], [5, 2], [5, 8]]
        assert _at_angle(fp) == 180.0


class TestLayerFlipMap:
    def test_all_entries_are_symmetric(self):
        for src, dst in LAYER_FLIP_MAP.items():
            assert LAYER_FLIP_MAP.get(dst) == src, f"{src} -> {dst} has no reverse mapping"


def test_normalize_number_preserves_large_ints():
    """Values above 2**53 must not be routed through float and truncated."""
    value = 2**53 + 1
    result = normalize_number(value)
    assert result == value
    assert isinstance(result, int)


def test_normalize_number_rejects_non_contract_types():
    for value in (True, Decimal("1.0"), "1.0", None, np.int64(3)):
        with pytest.raises(TypeError):
            normalize_number(value)


def test_normalize_number_numpy_scalars_follow_isinstance():
    """numpy.int64 is not an int; numpy.float64 is a float subclass.

    Measured with numpy 2.2.6: ``isinstance(np.int64(3), int)`` is False and
    ``isinstance(np.float64(3.0), float)`` is True.  A plain ``isinstance``
    check therefore rejects int64/float32 while letting float64 through, so
    callers holding numpy scalars must convert with ``int()``/``float()`` at
    the boundary rather than rely on ``normalize_number``.  Because float64
    passes that check, integral values such as 3.0 normalise to ``int``,
    while a fractional 2.5 stays a ``numpy.float64`` unchanged.
    """
    with pytest.raises(TypeError):
        normalize_number(np.float32(3.0))
    integral = normalize_number(np.float64(3.0))
    assert integral == 3
    assert isinstance(integral, int)
    fractional = normalize_number(np.float64(2.5))
    assert isinstance(fractional, np.float64)
    assert not isinstance(fractional, int)
