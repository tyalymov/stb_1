"""``longpole cmake-module``: what a CMake module needs to know about this longpole.

A project can record its builds without ``longpole enable`` by including a
CMake module, ``include(longpole OPTIONAL)``, that registers
``longpole capture`` as the instrumentation callback. The module is a copy
kept in the project, so it can be older or newer than the longpole that
runs the callback. The two agree on one number, :data:`MODULE_PROTOCOL`:
the module asks for it at every configure and passes it to ``capture``.
"""

from __future__ import annotations

from longpole import output
from longpole.errors import UsageError

MODULE_PROTOCOL = 1
"""Version of the callback line the module writes; raise it when that line changes incompatibly."""


def cmake_module(*, protocol: bool = False) -> int:
    """Print what the CMake module of longpole needs to know.

    Args:
        protocol: Print the module protocol this longpole speaks, a whole number, and nothing else.

    Raises:
        UsageError: ``--protocol`` is not given; it is the only thing to print so far.
    """
    if not protocol:
        raise UsageError("nothing to print without --protocol")
    output.stdout(str(MODULE_PROTOCOL))
    return 0
