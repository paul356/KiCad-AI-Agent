"""Helpers for working around known bugs in the skip library.

The skip library fails to expose ``SymbolPin`` wrapper objects for
single-pin symbols (power nets like VCC/GND/PWR_FLAG and test-point
footprints).  When ``sym.pin`` is iterated on such symbols Python falls back
via ``__getattr__`` to the raw ``ParsedValue``, yielding the pin's children
(number string and UUID) instead of ``SymbolPin`` objects.  Every
``pin.number`` / ``pin.location`` access then raises ``AttributeError``
silently, leaving callers with no pin data.

:func:`sym_pin_world_coords` provides a single canonical implementation.
It scopes the raw lib-symbol definition to the placed unit (KiCad
sub-symbols are named ``<NAME>_<unit>_<style>``; see
``docs/skip_library_notes.md`` §7), then falls back to the per-unit
``SymbolPin`` wrappers and finally to the raw lib-symbol definition for
single-pin symbols.  In every case the pin position is computed here with
the correct CCW rotation, because skip's own ``SymbolPin.location`` uses
``AtValue.rotate90degrees``, which rotates the wrong way (CW in lib space)
and misplaces every pin of 90°/270°-rotated symbols (see
``docs/skip_library_notes.md`` §6).
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any, NamedTuple

log = logging.getLogger(__name__)

# KiCad names a library symbol's body-style/unit sub-symbols
# ``<NAME>_<unit>_<style>``.  Unit 0 means "shared by every unit" and style 0
# means "shared by every body style" (De Morgan variants use style 2).
_SUB_SYMBOL_NAME_RE = re.compile(r"^(?P<base>.+)_(?P<unit>\d+)_(?P<style>\d+)$")


class PinWorldCoords(NamedTuple):
    """Absolute schematic position and exit direction of one pin."""

    number: str  # pin number label, e.g. "1", "2", "A3"
    name: str  # pin name, e.g. "VCC", "GND", "GPIO1"
    electrical_type: str  # e.g. "input", "output", "bidirectional", "power_in"
    x: float  # absolute schematic X (mm)
    y: float  # absolute schematic Y (mm)
    angle: float  # wire-exit direction in degrees (KiCad file-angle
    #   convention, CCW on screen): 0=right, 90=up, 180=left, 270=down


def _parsed_text(value: Any) -> str:
    """Return the text of a skip ``ParsedValue`` without testing truthiness.

    For single-pin symbols skip exposes ``LibSymbolPin.name`` / ``.number``
    as ``ParsedValue`` objects whose ``__bool__`` returns a str (raising
    ``TypeError``) and whose ``__str__`` renders the raw s-expression.
    Reading the wrapped ``.value`` directly avoids both traps.  KiCad's
    unnamed-pin marker ``"~"`` is returned unchanged, matching the
    multi-pin wrapper path and the documented tool contract.
    """
    if value is None:
        return ""
    raw = getattr(value, "value", value)
    return "" if raw is None else str(raw)


def _symbol_ref(sym: Any) -> str:
    """Return a placed symbol's reference designator, or ``"<unknown>"``."""
    try:
        return str(sym.property.Reference.value)
    except Exception:
        return "<unknown>"


def _pin_electrical_type(pin: Any) -> str:
    """Extract the electrical type from a SymbolPin.

    Accesses the pin's underlying library symbol definition to read the
    electrical type string (e.g. "input", "output", "power_in").
    """
    try:
        return str(pin._lib_sym_pin.wrapped_parsed_value.value[0])
    except Exception:
        return ""


def _lib_pin_electrical_type(lib_pin: Any) -> str:
    """Extract the electrical type from a LibSymbolPin."""
    try:
        return str(lib_pin.wrapped_parsed_value.value[0])
    except Exception:
        return ""


def _pin_world_from_lib(
    lib_pin: Any,
    sym_at: Any,
    mirror_val: str | None,
    placement_rot: int,
    num: str,
    name: str,
    etype: str,
) -> PinWorldCoords:
    """Compute one pin's world coords from its lib-space definition.

    Applies the same chain as
    :func:`kcaa.utils.symbol_geometry.lib_bbox_to_world`, in lib (Y-up, CCW)
    space:

      1. mirror (``"x"`` flips lib x → -x; ``"y"`` flips lib y → -y),
      2. placement rotation (CCW, via ``symbol_geometry._rotate_lib_point``),
      3. translate by the anchor,
      4. Y-flip: ``world_y = sym_y - rel_y``.

    The pin exit angle (wire-leave direction) is the stub angle reversed:
    the lib pin angle is tip-to-body in the CCW lib frame, so the
    body-to-tip exit direction in the same CCW file-angle convention is
    ``exit = (angle + 180) % 360`` (0=right, 90=up, 180=left, 270=down on
    screen).

    Mirror axis semantics: KiCad's ``(mirror x)`` negates lib *x* (flip
    through the vertical axis) and ``(mirror y)`` negates lib *y*.  A
    negated axis reverses that axis' cardinal directions: x-flip swaps
    0°/180°, y-flip swaps 90°/270° (angles along the flipped axis get
    +180°, the other two are unchanged).  Verified against
    ``MotorCell.kicad_sch`` J14 (``(mirror x)`` at 90°): the three pin
    wire endpoints sit at x = anchor − 2.54, i.e. lib x is negated —
    the earlier label-swapped implementation put them at x = anchor + 2.54.
    """
    from kcaa.utils.symbol_geometry import _rotate_lib_point

    rel_raw = [float(v) for v in copy.deepcopy(lib_pin.at.value)]
    lx = rel_raw[0]
    ly = rel_raw[1]
    lib_angle = float(rel_raw[2]) if len(rel_raw) > 2 else 0.0

    if mirror_val == "x":
        lx = -lx
        if lib_angle % 180 == 0:
            lib_angle = (lib_angle + 180) % 360
    elif mirror_val == "y":
        ly = -ly
        if lib_angle % 180 != 0:
            lib_angle = (lib_angle + 180) % 360

    # KiCad rotates symbols counter-clockwise in the lib Y-up frame.  Note:
    # skip's rotate90degrees() is CW and wrong for 90°/270° positions (error
    # (2·y, 2·x) — see docs/skip_library_notes.md §6); the angle accumulates
    # the same number of 90° steps either way, so only x/y are affected here.
    rx, ry = _rotate_lib_point(lx, ly, placement_rot)

    wx = round(sym_at.x + rx, 4)
    wy = round(sym_at.y - ry, 4)  # lib Y axis is flipped

    stub_angle = (lib_angle + placement_rot) % 360.0
    return PinWorldCoords(
        number=num,
        name=name,
        electrical_type=etype,
        x=wx,
        y=wy,
        # wire-exit = stub angle reversed, CCW file-angle convention
        angle=(stub_angle + 180.0) % 360.0,
    )


def _symbol_unit(sym: Any) -> tuple[int, bool]:
    """Return ``(unit_number, known)`` for a placed symbol.

    KiCad writes ``(unit N)`` on every placed symbol and defaults to unit 1
    when the token is absent (older files, hand-written fixtures).  A
    missing/unreadable/out-of-range value is reported as unit 1 with
    ``known=False`` so the caller can say that per-unit filtering was not
    possible instead of silently pretending it knew the unit.
    """
    try:
        raw = sym.unit
        value = getattr(raw, "value", raw)
        if value is None:
            return 1, False
        unit = int(value)
    except (AttributeError, TypeError, ValueError):
        return 1, False
    if unit < 1:
        return 1, False
    return unit, True


def _symbol_body_style(sym: Any) -> int:
    """Return the placed symbol's body style (KiCad's De Morgan variant).

    ``(body_style 1)`` is the normal body and is what KiCad omits for
    ordinary symbols; style 2 is the alternate (De Morgan) body.  A missing
    or non-positive value defaults to 1.
    """
    try:
        raw = sym.body_style
        value = getattr(raw, "value", raw)
        if value is None:
            return 1
        style = int(value)
    except (AttributeError, TypeError, ValueError):
        return 1
    return style if style > 0 else 1


def _lib_declares_demorgan(lib_sym: Any) -> bool:
    """Return True when the library symbol declares the De Morgan body style.

    Implementation rule: a body-styles token counts only when it is exactly
    the lowercase ``demorgan`` (after stripping whitespace); multi-value
    lists are searched token by token.  This is equivalent to
    ``kicad-cli`` only for libraries written by KiCad itself, which always
    emit the single unquoted lowercase token ``(body_styles demorgan)``.
    Hand-edited forms (uppercase, quoted, multiple tokens, other values)
    are not a compatibility target: their CLI behaviour is not promised
    and this helper applies the single rule above.  A quoted spelling is
    normalised to ``demorgan`` by skip and therefore counts here; see
    docs/skip_library_notes.md §7 for the measured deviations.
    """
    try:
        raw = lib_sym.body_styles
    except Exception:
        return False
    if raw is None:
        return False
    value = getattr(raw, "value", raw)
    if isinstance(value, str):
        tokens = [value]
    else:
        try:
            tokens = [str(token) for token in value]
        except TypeError:
            tokens = [str(value)]
    return any(token.strip() == "demorgan" for token in tokens)


def _lib_unit_pins(lib_sym: Any, unit: int, body_style: int) -> list[Any] | None:
    """Return the lib pins that belong to one unit/body-style, or ``None``.

    skip exposes a library symbol's sub-symbols through
    ``lib_sym.symbol``; each sub-symbol is a ``ParsedValue`` whose
    ``.value`` is the KiCad sub-symbol name ``<NAME>_<unit>_<style>`` and
    whose ``.pin`` is that sub-symbol's pin collection.  KiCad's semantics
    (verified against ``kicad-cli`` output and the ecc83 demo library):

    * unit 0 = shared by every unit, style 0 = shared by every body style;
    * a placed symbol of unit ``U`` / style ``B`` owns the pins of the
      sub-symbols with unit in ``{0, U}`` and style in ``{0, B}``;
    * style 2 exists only when the symbol declares ``(body_styles
      demorgan)``; without it only style 0 applies (as in ``kicad-cli``).

    Pin numbers are unique per library symbol; overlap between selected
    sub-symbols is collapsed first-wins so one unit never reports the same
    pin twice.

    Returns ``None`` when the symbol does not expose per-unit sub-symbols
    (e.g. a mock or a library entry without ``<NAME>_<unit>_<style>``
    children), so the caller can fall back to the unscoped definition.
    """
    try:
        subsymbols = list(lib_sym.symbol)
    except Exception:
        return None
    if not subsymbols:
        return None

    # Body style 2 (De Morgan) exists only when the symbol declares it;
    # otherwise kicad-cli ignores every ``_<unit>_2`` sub-symbol and the
    # placement keeps just the style-0 pins.  Mirror that instead of
    # selecting style 2 by name alone.
    demorgan_declared = _lib_declares_demorgan(lib_sym)
    allowed_styles = {0}
    if body_style == 1:
        allowed_styles.add(1)
    elif body_style == 2 and demorgan_declared:
        allowed_styles.add(2)

    pins: list[Any] = []
    seen: set[str] = set()
    for sub in subsymbols:
        try:
            name = str(sub.value)
        except Exception:
            return None
        match = _SUB_SYMBOL_NAME_RE.match(name)
        if match is None:
            # Unparseable sub-symbol name: the per-unit split is unknown,
            # so do not guess by index (skip's own `symbol[unit - 1]` does
            # exactly that and is wrong whenever a common `_0_n` graphics
            # sub-symbol precedes the unit sub-symbols).
            return None
        if int(match.group("unit")) not in (0, unit):
            continue
        if int(match.group("style")) not in allowed_styles:
            continue
        try:
            sub_pins = list(sub.pin)
        except (AttributeError, TypeError):
            # A sub-symbol without pins (pure graphics) is normal.
            continue
        for lib_pin in sub_pins:
            number = _parsed_text(lib_pin.number)
            if number in seen:
                continue
            seen.add(number)
            pins.append(lib_pin)
    return pins


def _resolve_lib_pins(
    lib_pins: list[Any],
    sym_at: Any,
    mirror_val: str | None,
    placement_rot: int,
    ref: str,
) -> list[PinWorldCoords]:
    """Build :class:`PinWorldCoords` for a list of lib pins.

    Emits one summary warning per symbol when any pin cannot be resolved,
    rather than one per pin for a single root cause.
    """
    results: list[PinWorldCoords] = []
    failed = 0
    first_error: Exception | None = None
    for lib_pin in lib_pins:
        try:
            results.append(
                _pin_world_from_lib(
                    lib_pin,
                    sym_at,
                    mirror_val,
                    placement_rot,
                    _parsed_text(lib_pin.number),
                    _parsed_text(lib_pin.name),
                    _lib_pin_electrical_type(lib_pin),
                )
            )
        except Exception as exc:
            failed += 1
            if first_error is None:
                first_error = exc
            log.debug(
                "sym_pin_world_coords: failed to resolve pin %r of %s: %s",
                lib_pin,
                ref,
                exc,
            )
    if failed:
        log.warning(
            "sym_pin_world_coords: failed to resolve %d pin(s) of %s "
            "from the raw lib definition; first error: %s",
            failed,
            ref,
            first_error,
        )
    return results


def sym_pin_world_coords(sym: Any) -> list[PinWorldCoords]:
    """Return world coordinates and exit angle for every pin of a placed symbol.

    Handles the known skip library bug for single-pin symbols (power symbols
    such as VCC, GND, PWR_FLAG and TestPoint footprints) by falling back to
    the raw lib-symbol definition when the ``SymbolPin`` wrapper path yields
    no results.

    Multi-unit symbols are scoped to the placed unit before anything is
    flattened: the lib symbol's sub-symbols (``<NAME>_<unit>_<style>``)
    are the authoritative per-unit pin source, because skip's own
    ``lib_symbol.symbol[unit - 1]`` index is off whenever a shared
    ``<NAME>_0_<style>`` sub-symbol precedes the unit ones
    (docs/skip_library_notes.md §7).

    Positions are always computed here from lib pin definitions — skip's
    ``SymbolPin.location`` relies on ``AtValue.rotate90degrees``, which is CW
    and misplaces pins of 90°/270°-rotated symbols (docs/skip_library_notes.md
    §6).  Angles use the CCW file-angle exit conversion ``(angle + 180) % 360``.

    Args:
        sym: A placed symbol object from a ``skip.Schematic`` (the items
            yielded by ``sch.symbol``).

    Returns:
        List of :class:`PinWorldCoords` named tuples, one per pin.  Empty on
        any unrecoverable error.
    """
    from skip.at_location import AtValue  # local to avoid circular imports

    results: list[PinWorldCoords] = []

    try:
        at_value = sym.at.value
    except Exception as exc:
        # Without an anchor there is no coordinate frame for any pin; the
        # empty result cannot hide a resolvable pin.
        log.debug(
            "sym_pin_world_coords: cannot read position of %s: %s",
            _symbol_ref(sym),
            exc,
        )
        return results
    if at_value is None:
        log.debug(
            "sym_pin_world_coords: position of %s is None (sym.at.value)",
            _symbol_ref(sym),
        )
        return results
    try:
        sym_at = AtValue(at_value)
    except Exception as exc:
        # Same as above: a broken anchor makes every pin unresolvable.
        log.debug(
            "sym_pin_world_coords: cannot parse position of %s: %s",
            _symbol_ref(sym),
            exc,
        )
        return results

    # Determine mirroring (if any)
    mirror_val: str | None = None
    try:
        mv = sym.mirror.value
        mirror_val = mv.value() if hasattr(mv, "value") else mv
    except AttributeError:
        pass

    try:
        placement_rot = int(round(float(sym_at.rotation))) % 360
    except Exception as exc:
        # Without a placement rotation no pin can be positioned; this cannot
        # hide a pin that was otherwise resolvable.
        log.debug(
            "sym_pin_world_coords: cannot read rotation of %s: %s",
            _symbol_ref(sym),
            exc,
        )
        return results

    ref = _symbol_ref(sym)
    unit_no, unit_known = _symbol_unit(sym)
    body_style = _symbol_body_style(sym)

    lib_sym = None
    try:
        lib_sym = sym.lib_symbol
    except Exception as exc:
        # No usable lib symbol means no raw pin source; the wrapper path
        # below may still resolve pins from the wrapper's own lib pin.
        log.debug(
            "sym_pin_world_coords: cannot read lib symbol of %s: %s",
            ref,
            exc,
        )

    # ---- Preferred path: this unit's slice of the lib definition ---------
    # The raw lib symbol enumerates the pins of *every* unit.  Left
    # unscoped, a multi-unit symbol reports every unit's pins at each
    # instance anchor (ghost pins).  Scope them by sub-symbol name
    # (``<NAME>_<unit>_<style>``) whenever the library entry exposes them.
    unit_pins = _lib_unit_pins(lib_sym, unit_no, body_style) if lib_sym is not None else None
    if unit_pins is not None:
        if not unit_pins:
            log.debug(
                "sym_pin_world_coords: unit %d (body style %d) of %s has no pins",
                unit_no,
                body_style,
                ref,
            )
        return _resolve_lib_pins(unit_pins, sym_at, mirror_val, placement_rot, ref)

    # ---- Legacy path: per-unit SymbolPin wrappers ------------------------
    # Reached only when the lib symbol does not expose unit sub-symbols
    # (e.g. hand-built objects).  Each SymbolPin carries its own per-unit
    # lib definition (``_lib_sym_pin``), which we use to recompute the
    # position with the correct CCW matrix instead of skip's
    # ``pin.location`` (wrong for 90°/270°).
    had_wrappers = False
    pin_elements = getattr(sym, "pin", None)
    if pin_elements is None or pin_elements is False:
        log.debug(
            "sym_pin_world_coords: symbol %s has no pin elements",
            ref,
        )
    else:
        try:
            pin_iterator = iter(pin_elements)
        except TypeError as exc:
            log.debug(
                "sym_pin_world_coords: pin elements of %s are not iterable: %s",
                ref,
                exc,
            )
        else:
            try:
                for pin in pin_iterator:
                    had_wrappers = True
                    try:
                        results.append(
                            _pin_world_from_lib(
                                pin._lib_sym_pin,
                                sym_at,
                                mirror_val,
                                placement_rot,
                                str(pin.number),
                                str(pin.name) if pin.name else "",
                                _pin_electrical_type(pin),
                            )
                        )
                    except AttributeError as exc:
                        log.debug(
                            "sym_pin_world_coords: failed to resolve wrapper pin %r of %s: %s",
                            pin,
                            ref,
                            exc,
                        )
                        continue
            except (AttributeError, TypeError) as exc:
                # Pins resolved before the iterator failed stay in results;
                # log what was dropped after that point.
                log.debug(
                    "sym_pin_world_coords: pin iteration of %s stopped early: %s",
                    ref,
                    exc,
                )

    if results:
        return results

    # ---- Last resort: every pin of the raw lib definition ----------------
    # Triggered for single-pin symbols (power nets, PWR_FLAG, TestPoint,
    # MountingHole_Pad) where skip does not produce SymbolPin wrappers, and
    # when a library entry has no parseable ``<NAME>_<unit>_<style>``
    # sub-symbols.  Without per-unit sub-symbols the unit cannot be
    # honoured; the warning below states that degradation explicitly.
    lib_sym_readable = False
    lib_pins_known = False
    lib_pin_count = 0
    failed = 0

    if lib_sym is not None:
        lib_sym_readable = True
        try:
            lib_pins = list(lib_sym.pin)
            lib_pins_known = True
        except Exception as exc:
            log.debug(
                "sym_pin_world_coords: cannot enumerate lib pins of %s: %s",
                ref,
                exc,
            )
            lib_pins = []
        lib_pin_count = len(lib_pins)
        results = _resolve_lib_pins(lib_pins, sym_at, mirror_val, placement_rot, ref)
        failed = lib_pin_count - len(results)

    if failed:
        # _resolve_lib_pins already emitted the one summary warning for
        # this root cause; adding the unit-scope warning would duplicate it.
        pass
    elif lib_pin_count > 1:
        if unit_known:
            log.warning(
                "sym_pin_world_coords: cannot scope the raw lib definition of %s "
                "to unit %d (no per-unit sub-symbols); using all %d pins",
                ref,
                unit_no,
                lib_pin_count,
            )
        else:
            log.warning(
                "sym_pin_world_coords: cannot determine the unit of %s; "
                "using all %d pins from the raw lib definition "
                "(per-unit filtering skipped)",
                ref,
                lib_pin_count,
            )
    elif results:
        log.debug(
            "sym_pin_world_coords: resolved %d pin(s) of %s from the raw "
            "lib definition (single-pin symbol)",
            len(results),
            ref,
        )
    elif not lib_sym_readable or not lib_pins_known or had_wrappers:
        # Unreadable definition, unknown pin list, or placed pin
        # elements that yielded nothing: something is really wrong.
        log.warning(
            "sym_pin_world_coords: no pin data for %s from SymbolPin "
            "wrappers or the raw lib definition",
            ref,
        )
    else:
        # Readable lib definition that legitimately declares no pins
        # (logo, graphic, fiducial, padless mounting hole).
        log.debug(
            "sym_pin_world_coords: symbol %s has no pins in its lib definition",
            ref,
        )

    return results
