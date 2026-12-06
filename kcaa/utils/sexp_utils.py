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

    Contract: *value* must be an ``int`` or ``float``.  ``int`` values are
    returned unchanged (never round-tripped through ``float``, so values
    above 2**53 are not truncated); integral ``float`` values become ``int``;
    other ``float`` values are returned as-is.  ``bool``, ``Decimal``, numeric
    strings, and all other types are outside the contract and raise
    :class:`TypeError`.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"normalize_number() expects int or float, got {type(value).__name__}")
    if isinstance(value, int):
        return value
    if value.is_integer():
        return int(value)
    return value
