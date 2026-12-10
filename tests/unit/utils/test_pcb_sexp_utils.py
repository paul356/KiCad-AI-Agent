"""Tests for PCB S-expression load/save atomicity and encoding."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import sexpdata

from kcaa.utils import atomic_io, pcb_sexp_utils
from kcaa.utils.pcb_sexp_utils import load_pcb, save_pcb

PCB_TEXT = '(kicad_pcb (version 20240108) (generator "kcaa") (layers))\n'


def _tmp_files(directory: Path) -> list[Path]:
    return list(directory.glob("*.tmp"))


def _stage_pcb(tmp_path: Path) -> tuple[Path, list]:
    path = tmp_path / "board.kicad_pcb"
    path.write_text(PCB_TEXT, encoding="utf-8")
    return path, load_pcb(str(path))


def test_save_pcb_backs_up_previous_version(tmp_path: Path) -> None:
    path, data = _stage_pcb(tmp_path)
    original = path.read_bytes()

    bak = save_pcb(str(path), data)

    assert bak == str(path) + ".bak"
    assert Path(bak).read_bytes() == original
    assert path.read_text(encoding="utf-8").startswith("(kicad_pcb")
    assert _tmp_files(tmp_path) == []


def test_serialize_failure_leaves_target_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, data = _stage_pcb(tmp_path)
    original = path.read_bytes()

    def _explode(tree: object) -> str:
        raise ValueError("bad tree")

    monkeypatch.setattr(pcb_sexp_utils, "_serialize", _explode)

    with pytest.raises(ValueError, match="bad tree"):
        save_pcb(str(path), data)

    assert path.read_bytes() == original
    assert not (tmp_path / "board.kicad_pcb.bak").exists()
    assert _tmp_files(tmp_path) == []


def test_write_failure_keeps_target_and_removes_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, data = _stage_pcb(tmp_path)
    original = path.read_bytes()

    def _fail_replace(source: str, target: str) -> None:
        raise OSError("rename refused")

    monkeypatch.setattr(atomic_io.os, "replace", _fail_replace)

    with pytest.raises(OSError, match="rename refused"):
        save_pcb(str(path), data)

    assert path.read_bytes() == original
    assert Path(str(path) + ".bak").read_bytes() == original
    assert _tmp_files(tmp_path) == []


def test_load_pcb_rejects_gbk_with_guidance(tmp_path: Path) -> None:
    path = tmp_path / "board.kicad_pcb"
    path.write_bytes("(kicad_pcb 中文)".encode("gbk"))

    with pytest.raises(ValueError) as excinfo:
        load_pcb(str(path))

    message = str(excinfo.value)
    assert "not valid UTF-8" in message
    assert ".bak" in message


# --- Reflow must never rewrite string literals ------------------------------
# The readability pass inserts newlines before top-level element names.  It
# used to run that regex over the whole dump, so a text literal containing
# "(gr_line" / "(net 3)" / "(uuid" gained a line break and the board text
# changed.  The oracle below is the pre-fix implementation, frozen to prove
# that ordinary boards still serialise byte-for-byte identically.

_BOARD_WITH_TEXT = (
    Path(__file__).resolve().parents[1] / "tools" / "fixtures" / "test_board_with_text.kicad_pcb"
)
_TESTS_ROOT = Path(__file__).resolve().parents[2]
_KICAD_PCB_FIXTURES = sorted(_TESTS_ROOT.rglob("*.kicad_pcb"))

# Local copy of the pre-fix element list and algorithm: the oracle must not
# depend on the module under test.
_PRE_FIX_NEWLINE_ELEMENTS = [
    "footprint",
    "net",
    "segment",
    "via",
    "zone",
    "gr_line",
    "gr_arc",
    "gr_text",
    "gr_rect",
    "gr_circle",
    "gr_curve",
    "arc",
    "generated",
    "embedded_fonts",
    "layers",
    "setup",
    "general",
]


def _pre_fix_serialize(data: list) -> str:
    text = sexpdata.dumps(data)
    for elname in _PRE_FIX_NEWLINE_ELEMENTS:
        text = re.sub(r"\(\s*" + elname + r"\b", f"\n({elname}", text)
    return text


def test_serialize_keeps_element_names_inside_strings() -> None:
    text = 'see (gr_line (start 0 0)) (net 3) (uuid abc) here\nq"\\'
    node = [sexpdata.Symbol("kicad_pcb"), [sexpdata.Symbol("gr_text"), text]]

    out = pcb_sexp_utils._serialize(node)

    # Exactly one reflow newline (before the top-level gr_text); none may
    # appear inside the quoted string.
    assert out.count("\n") == 1
    assert out.startswith("(kicad_pcb \n(gr_text ")
    assert sexpdata.loads(out)[1][1] == text


def test_save_pcb_round_trips_element_names_in_text(tmp_path: Path) -> None:
    path = tmp_path / "board.kicad_pcb"
    text = 'see (gr_line (start 0 0)) (net 3) (uuid abc)\nq"\\'
    data = [sexpdata.Symbol("kicad_pcb"), [sexpdata.Symbol("gr_text"), text]]

    save_pcb(str(path), data)

    assert load_pcb(str(path))[1][1] == text
    # The top-level element still starts its own line.
    assert "\n(gr_text " in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "board",
    _KICAD_PCB_FIXTURES,
    ids=[str(path.relative_to(_TESTS_ROOT)) for path in _KICAD_PCB_FIXTURES],
)
def test_serialize_unchanged_for_real_board(board: Path) -> None:
    data = load_pcb(str(board))
    serialized = pcb_sexp_utils._serialize(data)

    assert serialized == _pre_fix_serialize(data)
    # Reparse-then-serialise is idempotent.
    assert pcb_sexp_utils._serialize(sexpdata.loads(serialized)) == serialized


def test_save_is_idempotent_for_real_board(tmp_path: Path) -> None:
    data = load_pcb(str(_BOARD_WITH_TEXT))
    first = tmp_path / "first.kicad_pcb"
    save_pcb(str(first), data)

    second = tmp_path / "second.kicad_pcb"
    save_pcb(str(second), load_pcb(str(first)))

    assert second.read_bytes() == first.read_bytes()


def test_serialize_handles_escaped_quote_inside_bare_atom() -> None:
    """A quoted-away ``"`` in a bare atom must not open a string.

    sexpdata emits a symbol containing a quote as ``a\\"b`` without
    delimiters.  A split-on-strings reflow would pair that escape with the
    next real delimiter and corrupt the following literal.
    """
    data = [
        sexpdata.Symbol("kicad_pcb"),
        [sexpdata.Symbol("foo"), sexpdata.Symbol('a"b')],
        [sexpdata.Symbol("gr_text"), "keep (net 3) literal"],
    ]

    out = pcb_sexp_utils._serialize(data)

    parsed = sexpdata.loads(out)
    assert parsed[2][1] == "keep (net 3) literal"
    assert out.count("\n") == 1  # only the top-level gr_text reflow


def test_save_pcb_round_trips_escaped_quote_in_bare_atom(tmp_path: Path) -> None:
    data = [
        sexpdata.Symbol("kicad_pcb"),
        [sexpdata.Symbol("foo"), sexpdata.Symbol('a"b')],
        [sexpdata.Symbol("gr_text"), "keep (net 3) literal"],
    ]
    path = tmp_path / "board.kicad_pcb"

    save_pcb(str(path), data)

    assert load_pcb(str(path))[2][1] == "keep (net 3) literal"
