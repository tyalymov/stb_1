"""``longpole cmake-module``: what a CMake module needs to know about this longpole.

A project can record its builds without ``longpole enable`` by including a
CMake module, ``include(longpole OPTIONAL)``, that registers
``longpole capture`` as the instrumentation callback. The module is a copy
kept in the project, so it can be older or newer than the longpole that
runs the callback. The two agree on one number, :data:`MODULE_PROTOCOL`:
the module asks for it at every configure and passes it to ``capture``.
"""

from __future__ import annotations

from importlib import resources
from typing import Annotated

from cyclopts import Parameter

from longpole import output
from longpole.plugins import engine
from longpole.plugins.api import CAPTURE

MODULE_PROTOCOL = 1
"""Version of the callback line the module writes; raise it when that line changes incompatibly."""


def module_text() -> str:
    """The CMake module that ships with this longpole, as one string."""
    return resources.files("longpole.cmake").joinpath("longpole.cmake").read_text("utf-8")


def cmake_module(
    *,
    protocol: bool = False,
    plugins: Annotated[
        str | None,
        Parameter(
            name="--plugins",
            help="with --protocol, check these capture masks; see the plugins option of capture",
        ),
    ] = None,
) -> int:
    """Print the CMake module that records a build tree through include(longpole).

    Save the output into the project and include it after project(), and every
    configure, build, install and test run of the tree is recorded with no
    'longpole enable' step. Keep the copy in the repository and write it again
    after upgrading longpole; a capture refuses a module of another protocol.

        longpole cmake-module > cmake/longpole.cmake

    In the top-level CMakeLists.txt, after project():

        list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
        include(longpole OPTIONAL)

    The module header lists its cache variables.

    Args:
        protocol: Print the module protocol this longpole speaks, a whole number, and nothing else.
        plugins: With --protocol, also check these capture masks and fail with the reason when
            they cannot record; the module asks at configure instead of failing at every hook.

    Raises:
        UsageError: --plugins is malformed or selects no capture plugin.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
    """
    if protocol and plugins is not None:
        engine.select(plugins, CAPTURE)
    output.stdout(str(MODULE_PROTOCOL) if protocol else module_text())
    return 0
