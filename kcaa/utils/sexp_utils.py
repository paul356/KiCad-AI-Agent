"""Helpers for reading ``sexpdata`` parse trees."""

from typing import Any

__all__ = ["normalize_number", "sym_str"]


def sym_str(value: Any) -> str:
    """Return *value* as a plain ``str``.

    ``sexpdata.Symbol`` (the default representation of unquoted symbol atoms) and
    ``sexpdata.String`` (produced only when a caller parses with
    ``string_to=sexpdata.String``) both subclass ``str`` but their ``__eq__``
    also requires the two sides to be the same class, so such an atom never
    compares equal to the plain ``str`` holding the same characters. Every
    ``Symbol`` or ``String`` atom read out of a parse tree must therefore go
    through ``str()`` before it is compared, used as a dict key, or returned to
    callers.

    Only equality fails: both classes hash exactly like ``str``, so
    hashes still match and a dict or set lookup still misses, because equality
    is checked after the hash.

    Write-back paths must keep the original atom and must not use this helper.
    """
    return str(value)


def normalize_number(value: int | float) -> int | float:
    """Return *value* as an ``int`` when it is integral.

    KiCad writes whole millimetre/degree values without a trailing ``.0``.
    Integral ints are returned unchanged and never round-trip through
    ``float``, so values above 2**53 are not truncated.  Integral floats
    become ints; non-integral values are returned as-is.
    """
    if isinstance(value, int):
        return value
    if value.is_integer():
        return int(value)
    return value
