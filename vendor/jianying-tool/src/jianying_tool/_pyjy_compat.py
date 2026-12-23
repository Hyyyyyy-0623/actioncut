"""Python 3.14 compatibility shim for pyJianYingDraft 0.3.0.

Its ``util.assign_attr_with_json`` collects class annotations with::

    for cls in obj.__class__.__mro__:
        if '__annotations__' in cls.__dict__:
            type_hints.update(cls.__annotations__)

On Python 3.14 that finds nothing -- PEP 649 evaluates annotations lazily, so the
class dict is not populated the way it used to be -- and the very first field
lookup raises ``KeyError: 'fps'``. Every code path that loads an existing draft
goes through it, so ``subtitle``, ``append-video`` and friends all fail on a
draft this toolkit itself created.

Smaller versions of Python are unaffected; the shim only installs when the
original behaviour is actually broken.
"""
from __future__ import annotations

import sys
import typing


def apply() -> bool:
    """Returns True if the workaround was installed."""
    if sys.version_info < (3, 14):
        return False
    try:
        from pyJianYingDraft import util
    except ModuleNotFoundError:
        return False
    if getattr(util.assign_attr_with_json, "_jy_tool_patched", False):
        return True

    def assign_attr_with_json(obj: object, attrs: list[str], json_data: dict) -> None:
        hints = typing.get_type_hints(type(obj))
        for attr in attrs:
            kind = hints.get(attr)
            if kind is not None and hasattr(kind, "import_json"):
                setattr(obj, attr, kind.import_json(json_data[attr]))
            elif kind is not None:
                setattr(obj, attr, kind(json_data[attr]))
            else:
                setattr(obj, attr, json_data[attr])

    assign_attr_with_json._jy_tool_patched = True          # type: ignore[attr-defined]
    util.assign_attr_with_json = assign_attr_with_json     # type: ignore[assignment]
    return True
