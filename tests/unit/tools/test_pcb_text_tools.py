"""Unit tests for kcaa/tools/pcb_text_tools.py (issue #402).

Covers board-level ``gr_text`` CRUD: add/list round-trips, layer and
silkscreen-minimum rejection without writes, escaping, rotation/position
updates, single-item deletion, the post-write read-back verification and
the documented bbox estimate.
"""

import asyncio
import json
import os
import shutil

import pytest
import sexpdata

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
BOARD_FIXTURE = os.path.join(FIXTURE_DIR, "test_board_with_text.kicad_pcb")
PRO_FIXTURE = os.path.join(FIXTURE_DIR, "test_board_with_text.kicad_pro")


class _MockMCP:
    def __init__(self):
        self.tools: dict = {}

    def tool(self):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def _get_tools() -> dict:
    from kcaa.tools.pcb_text_tools import register_pcb_text_tools

    mock = _MockMCP()
    register_pcb_text_tools(mock)
    return mock.tools


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def tools():
    return _get_tools()


@pytest.fixture
def board_copy(tmp_path):
    """Copy the text fixture board plus its project file to a temp dir."""
    board = tmp_path / "test_board_with_text.kicad_pcb"
    pro = tmp_path / "test_board_with_text.kicad_pro"
    shutil.copy(BOARD_FIXTURE, board)
    shutil.copy(PRO_FIXTURE, pro)
    return str(board)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _gr_text_nodes(path: str) -> list[list]:
    data = sexpdata.loads(_read_text(path))
    return [
        node
        for node in data
        if isinstance(node, list) and node and str(node[0]) == "gr_text"
    ]


def _item(tools, path, uuid):
    result = _run(tools["pcb_list_text"](pcb_path=path))
    for item in result["items"]:
        if item["uuid"] == uuid:
            return item
    raise AssertionError(f"uuid {uuid} not listed")


# ---------------------------------------------------------------------------
# 1. add → list round-trip
# ---------------------------------------------------------------------------


def test_add_then_list_round_trip(tools, board_copy):
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="HELLO", layer="F.SilkS", x=10, y=5
        )
    )
    assert "error" not in result
    assert result["uuid"]
    assert result["layer"] == "F.SilkS"
    assert result["at"] == {"x": 10.0, "y": 5.0, "rotation": 0.0}
    assert set(result["bbox"]) == {"x1", "y1", "x2", "y2"}
    assert result["pcb_path"] == board_copy
    assert result["backup_path"] == board_copy + ".bak"
    assert os.path.exists(result["backup_path"])

    listed = _run(tools["pcb_list_text"](pcb_path=board_copy))
    item = next(i for i in listed["items"] if i["uuid"] == result["uuid"])
    assert item["text"] == "HELLO"
    assert item["layer"] == "F.SilkS"
    assert item["at"] == result["at"]
    assert item["size"] == {"height": 1.0, "width": 1.0}
    assert item["thickness"] == pytest.approx(0.15)
    assert item["bold"] is False
    assert item["italic"] is False
    assert item["justify"] == []
    assert item["mirror"] is False
    assert item["locked"] is False
    assert set(item["bbox"]) == {"x1", "y1", "x2", "y2"}

    # uuid is stable across list calls and count includes the fixture text.
    assert _item(tools, board_copy, result["uuid"])["uuid"] == result["uuid"]
    assert listed["count"] == 4

    # center emits no justify clause at all.
    raw = _read_text(board_copy)
    node_line = next(line for line in raw.splitlines() if '"HELLO"' in line)
    assert "justify" not in node_line


def test_add_dry_run_writes_nothing(tools, board_copy):
    before = open(board_copy, "rb").read()
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="DRY",
            layer="F.SilkS",
            x=5,
            y=5,
            dry_run=True,
        )
    )
    assert result["dry_run"] is True
    assert result["uuid"] is None
    assert result["backup_path"] is None
    assert set(result["bbox"]) == {"x1", "y1", "x2", "y2"}
    assert open(board_copy, "rb").read() == before
    assert not os.path.exists(board_copy + ".bak")


# ---------------------------------------------------------------------------
# 2. mirror defaults
# ---------------------------------------------------------------------------


def test_back_side_defaults_to_mirrored(tools, board_copy):
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="BACK", layer="B.SilkS", x=10, y=10
        )
    )
    item = _item(tools, board_copy, result["uuid"])
    assert item["mirror"] is True
    node_line = next(line for line in _read_text(board_copy).splitlines() if '"BACK"' in line)
    assert "mirror" in node_line


def test_explicit_mirror_wins_and_front_defaults_false(tools, board_copy):
    back = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="BACK",
            layer="B.SilkS",
            x=10,
            y=10,
            mirror=False,
        )
    )
    assert _item(tools, board_copy, back["uuid"])["mirror"] is False

    front = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="FRONT", layer="F.SilkS", x=20, y=10
        )
    )
    assert _item(tools, board_copy, front["uuid"])["mirror"] is False

    explicit_front = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="FRONT2",
            layer="F.SilkS",
            x=30,
            y=10,
            mirror=True,
        )
    )
    assert _item(tools, board_copy, explicit_front["uuid"])["mirror"] is True


# ---------------------------------------------------------------------------
# 3. disallowed layers never write
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("layer", ["F.Cu", "B.Cu", "Edge.Cuts", "Margin", "F.CrtYd"])
def test_disallowed_layer_rejected_without_write(tools, board_copy, layer):
    before = open(board_copy, "rb").read()
    result = _run(
        tools["pcb_add_text"](pcb_path=board_copy, text="NOPE", layer=layer, x=1, y=1)
    )
    assert "error" in result
    assert layer in result["error"]
    assert "not a text layer" in result["error"]
    assert "F.SilkS" in result["error"]
    assert open(board_copy, "rb").read() == before
    assert not os.path.exists(board_copy + ".bak")


# ---------------------------------------------------------------------------
# 4. silkscreen minimums
# ---------------------------------------------------------------------------


def test_explicit_size_below_silk_minimum_rejected(tools, board_copy):
    before = open(board_copy, "rb").read()
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="TINY",
            layer="F.SilkS",
            x=5,
            y=5,
            size=(0.5, 0.5),
        )
    )
    assert result["error"].startswith("size 0.5 mm is below the silkscreen minimum 0.8 mm")
    assert "min_text_height" in result["error"]
    assert open(board_copy, "rb").read() == before

    # No minimum is enforced on fab layers.
    fab = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="TINY",
            layer="F.Fab",
            x=5,
            y=5,
            size=(0.5, 0.5),
        )
    )
    assert "error" not in fab
    assert _item(tools, board_copy, fab["uuid"])["size"] == {
        "height": 0.5,
        "width": 0.5,
    }


def test_explicit_thickness_below_silk_minimum_rejected(tools, board_copy):
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="THIN",
            layer="F.SilkS",
            x=5,
            y=5,
            thickness=0.02,
        )
    )
    assert "thickness 0.02 mm is below the silkscreen minimum 0.08 mm" in result["error"]
    assert "min_text_thickness" in result["error"]


def test_omitted_size_clamps_up_to_project_minimum(tools, tmp_path, board_copy):
    pro = tmp_path / "test_board_with_text.kicad_pro"
    data = json.loads(pro.read_text(encoding="utf-8"))
    data["board"]["design_settings"]["rules"]["min_text_height"] = 2.5
    data["board"]["design_settings"]["rules"]["min_text_thickness"] = 0.2
    pro.write_text(json.dumps(data), encoding="utf-8")

    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="BIG", layer="F.SilkS", x=5, y=5
        )
    )
    assert "error" not in result
    item = _item(tools, board_copy, result["uuid"])
    assert item["size"] == {"height": 2.5, "width": 2.5}
    assert item["thickness"] == pytest.approx(0.2)

    # An explicit default-sized item is below that project minimum.
    rejected = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="BIG",
            layer="F.SilkS",
            x=15,
            y=5,
            size=(1.0, 1.0),
        )
    )
    assert "below the silkscreen minimum 2.5 mm" in rejected["error"]


# ---------------------------------------------------------------------------
# 5. escaping
# ---------------------------------------------------------------------------


def test_quotes_backslash_and_newline_round_trip(tools, board_copy):
    text = 'a "quoted" \\ backslash\nsecond'
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text=text, layer="F.Fab", x=10, y=10
        )
    )
    assert "error" not in result

    raw = _read_text(board_copy)
    node_line = next(line for line in raw.splitlines() if "quoted" in line)
    assert '\\"' in node_line
    assert "\\\\" in node_line
    assert "\\n" in node_line

    # The in-memory list and a fresh sexpdata parse both recover the string.
    assert _item(tools, board_copy, result["uuid"])["text"] == text
    nodes = [node for node in _gr_text_nodes(board_copy) if node[1] == text]
    assert len(nodes) == 1


# ---------------------------------------------------------------------------
# 6. rotation / position
# ---------------------------------------------------------------------------


def test_rotation_and_position_update(tools, board_copy):
    at_ninety = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="ROT",
            layer="F.SilkS",
            x=10,
            y=10,
            rotation=90,
        )
    )
    assert at_ninety["at"]["rotation"] == 90.0
    bbox90 = at_ninety["bbox"]

    at_zero = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy,
            text="ROT",
            layer="F.SilkS",
            x=30,
            y=10,
            rotation=0,
        )
    )
    bbox0 = at_zero["bbox"]
    width0 = bbox0["x2"] - bbox0["x1"]
    height0 = bbox0["y2"] - bbox0["y1"]
    width90 = bbox90["x2"] - bbox90["x1"]
    height90 = bbox90["y2"] - bbox90["y1"]
    assert width90 == pytest.approx(height0)
    assert height90 == pytest.approx(width0)

    updated = _run(
        tools["pcb_update_text"](
            pcb_path=board_copy,
            uuid=at_ninety["uuid"],
            rotation=180,
            x=40,
            y=20,
        )
    )
    assert "error" not in updated
    assert updated["updated"] == {"x": 40.0, "y": 20.0, "rotation": 180.0}

    item = _item(tools, board_copy, at_ninety["uuid"])
    assert item["at"] == {"x": 40.0, "y": 20.0, "rotation": 180.0}
    assert item["uuid"] == at_ninety["uuid"]


# ---------------------------------------------------------------------------
# 7. update semantics
# ---------------------------------------------------------------------------


def test_update_changes_one_field_at_a_time(tools, board_copy):
    added = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="ORIGINAL", layer="F.SilkS", x=10, y=10
        )
    )
    uuid = added["uuid"]

    changed = _run(
        tools["pcb_update_text"](pcb_path=board_copy, uuid=uuid, text="UPDATED")
    )
    assert changed["updated"] == {"text": "UPDATED"}
    assert _item(tools, board_copy, uuid)["text"] == "UPDATED"

    changed = _run(tools["pcb_update_text"](pcb_path=board_copy, uuid=uuid, layer="F.Fab"))
    assert changed["updated"] == {"layer": "F.Fab"}
    assert _item(tools, board_copy, uuid)["layer"] == "F.Fab"

    changed = _run(
        tools["pcb_update_text"](pcb_path=board_copy, uuid=uuid, size=(1.5, 2.0))
    )
    assert changed["updated"] == {"size": {"height": 1.5, "width": 2.0}}
    assert _item(tools, board_copy, uuid)["size"] == {"height": 1.5, "width": 2.0}

    changed = _run(
        tools["pcb_update_text"](pcb_path=board_copy, uuid=uuid, justify="left top")
    )
    assert changed["updated"] == {"justify": ["left", "top"]}
    assert _item(tools, board_copy, uuid)["justify"] == ["left", "top"]

    # Style flags.
    changed = _run(
        tools["pcb_update_text"](
            pcb_path=board_copy, uuid=uuid, bold=True, italic=True, locked=True
        )
    )
    assert changed["updated"] == {"bold": True, "italic": True, "locked": True}
    item = _item(tools, board_copy, uuid)
    assert (item["bold"], item["italic"], item["locked"]) == (True, True, True)

    # Unknown uuid.
    missing = _run(
        tools["pcb_update_text"](
            pcb_path=board_copy, uuid="00000000-0000-0000-0000-000000000000", text="X"
        )
    )
    assert missing["error"] == (
        "No text item with uuid '00000000-0000-0000-0000-000000000000'"
    )

    # Invalid target layer is rejected without a write.
    before = open(board_copy, "rb").read()
    rejected = _run(
        tools["pcb_update_text"](pcb_path=board_copy, uuid=uuid, layer="F.Cu")
    )
    assert "not a text layer" in rejected["error"]
    assert open(board_copy, "rb").read() == before


def test_update_dry_run_leaves_file_untouched(tools, board_copy):
    added = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="KEEP", layer="F.SilkS", x=10, y=10
        )
    )
    before = open(board_copy, "rb").read()
    result = _run(
        tools["pcb_update_text"](
            pcb_path=board_copy, uuid=added["uuid"], text="CHANGED", dry_run=True
        )
    )
    assert result["dry_run"] is True
    assert result["updated"] == {"text": "CHANGED"}
    assert result["backup_path"] is None
    assert open(board_copy, "rb").read() == before
    assert _item(tools, board_copy, added["uuid"])["text"] == "KEEP"


# ---------------------------------------------------------------------------
# 8. delete
# ---------------------------------------------------------------------------


def test_delete_removes_exactly_one_item(tools, board_copy):
    removed = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="BYE", layer="F.SilkS", x=10, y=10
        )
    )
    remaining = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="STAY", layer="F.SilkS", x=20, y=10
        )
    )
    texts_before = {
        node[1] for node in _gr_text_nodes(board_copy)
    }
    lines_before = len(
        [
            node
            for node in sexpdata.loads(_read_text(board_copy))
            if isinstance(node, list) and node and str(node[0]) == "gr_line"
        ]
    )

    result = _run(tools["pcb_delete_text"](pcb_path=board_copy, uuid=removed["uuid"]))
    assert "error" not in result
    assert result["removed"]["uuid"] == removed["uuid"]
    assert result["removed"]["text"] == "BYE"
    assert result["backup_path"] == board_copy + ".bak"

    texts_after = {node[1] for node in _gr_text_nodes(board_copy)}
    assert texts_after == texts_before - {"BYE"}
    assert "STAY" in texts_after
    assert _item(tools, board_copy, remaining["uuid"])["text"] == "STAY"
    lines_after = len(
        [
            node
            for node in sexpdata.loads(_read_text(board_copy))
            if isinstance(node, list) and node and str(node[0]) == "gr_line"
        ]
    )
    assert lines_after == lines_before


def test_delete_unknown_uuid_errors(tools, board_copy):
    result = _run(
        tools["pcb_delete_text"](
            pcb_path=board_copy, uuid="00000000-0000-0000-0000-000000000000"
        )
    )
    assert result["error"] == (
        "No text item with uuid '00000000-0000-0000-0000-000000000000'"
    )


# ---------------------------------------------------------------------------
# 9. post-write verification is live
# ---------------------------------------------------------------------------


def test_read_back_verification_detects_tampered_write(tools, board_copy, monkeypatch):
    from kcaa.tools import pcb_text_tools

    real_load_pcb = pcb_text_tools.load_pcb
    calls = {"n": 0}

    def fake_load_pcb(path):
        data = real_load_pcb(path)
        calls["n"] += 1
        if calls["n"] == 2:  # the post-save verification re-read
            for node in data:
                if isinstance(node, list) and node and str(node[0]) == "gr_text":
                    node[1] = "TAMPERED"
        return data

    monkeypatch.setattr(pcb_text_tools, "load_pcb", fake_load_pcb)

    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="VERIFY", layer="F.SilkS", x=10, y=10
        )
    )
    assert "error" in result
    assert "Post-write verification failed" in result["error"]
    assert "text is 'TAMPERED'" in result["error"]
    assert "the file was already written" in result["error"]
    assert result["uuid"]


# ---------------------------------------------------------------------------
# 10. bbox model
# ---------------------------------------------------------------------------


def test_bbox_model_constants_drive_dimensions():
    from kcaa.utils.pcb_text_utils import _CHAR_ADVANCE_FACTOR, _LINE_PITCH_FACTOR, text_bbox

    single = text_bbox("ABCD", 0.0, 0.0, 0.0, 1.0, 1.0, [])
    assert single["x2"] - single["x1"] == pytest.approx(4 * _CHAR_ADVANCE_FACTOR)
    assert single["y2"] - single["y1"] == pytest.approx(1.0)

    two_lines = text_bbox("AB\nCD", 0.0, 0.0, 0.0, 1.0, 1.0, [])
    assert two_lines["y2"] - two_lines["y1"] == pytest.approx(1.0 + _LINE_PITCH_FACTOR)

    # Justification moves the anchor to the requested edge.
    left_top = text_bbox("AB", 10.0, 20.0, 0.0, 1.0, 1.0, ["left", "top"])
    assert left_top["x1"] == pytest.approx(10.0)
    assert left_top["y1"] == pytest.approx(20.0)
    assert left_top["x2"] == pytest.approx(10.0 + 2 * _CHAR_ADVANCE_FACTOR)
    assert left_top["y2"] == pytest.approx(21.0)

# ---------------------------------------------------------------------------
# User layers: UI aliases map to canonical file tokens and get declared
# ---------------------------------------------------------------------------


def test_user_drawings_alias_writes_canonical_layer(tools, board_copy):
    result = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="DWG", layer="User.Drawings", x=10, y=10
        )
    )
    assert "error" not in result
    assert result["layer"] == "User.Drawings"

    raw = _read_text(board_copy)
    # The file must use the canonical token; kicad-cli rejects the alias.
    assert '(layer "Dwgs.User")' in raw
    assert '(17 "Dwgs.User" user "User.Drawings")' in raw

    # Both the UI name and the file token filter to the same item.
    by_alias = _run(tools["pcb_list_text"](pcb_path=board_copy, layer="User.Drawings"))
    by_canonical = _run(tools["pcb_list_text"](pcb_path=board_copy, layer="Dwgs.User"))
    assert [item["uuid"] for item in by_alias["items"]] == [result["uuid"]]
    assert by_alias["count"] == by_canonical["count"] == 1
    assert by_alias["items"][0]["layer"] == "User.Drawings"


def test_user_layer_declared_once_and_round_trips(tools, board_copy):
    first = _run(
        tools["pcb_add_text"](pcb_path=board_copy, text="U1", layer="User.9", x=10, y=10)
    )
    second = _run(
        tools["pcb_add_text"](pcb_path=board_copy, text="U2", layer="User.9", x=20, y=10)
    )
    assert first["layer"] == second["layer"] == "User.9"

    raw = _read_text(board_copy)
    assert '(55 "User.9" user)' in raw
    assert raw.count('(55 "User.9" user)') == 1
    assert _item(tools, board_copy, first["uuid"])["layer"] == "User.9"
    assert _item(tools, board_copy, second["uuid"])["layer"] == "User.9"


def test_update_to_user_comments_writes_canonical_layer(tools, board_copy):
    added = _run(
        tools["pcb_add_text"](
            pcb_path=board_copy, text="NOTE", layer="F.SilkS", x=10, y=10
        )
    )
    changed = _run(
        tools["pcb_update_text"](
            pcb_path=board_copy, uuid=added["uuid"], layer="User.Comments"
        )
    )
    assert changed["updated"] == {"layer": "User.Comments"}

    raw = _read_text(board_copy)
    assert '(layer "Cmts.User")' in raw
    assert '(19 "Cmts.User" user "User.Comments")' in raw
    assert _item(tools, board_copy, added["uuid"])["layer"] == "User.Comments"
