from __future__ import annotations

__lazy_modules__ = {"tomllib"}

import sys

if sys.version_info < (3, 11):
    from tomli import TOMLDecodeError, load, loads
else:
    from tomllib import TOMLDecodeError, load, loads

__all__ = ["TOMLDecodeError", "load", "loads"]


def __dir__() -> list[str]:
    return __all__
