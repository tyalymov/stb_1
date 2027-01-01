"""longpole: build telemetry for CMake.

CMake 4.5 and later can record every configure, compile, link, custom
command and test step of a build. The CMake module, ``include(cmake/longpole.cmake)``,
asks CMake for those records, ``longpole capture`` keeps them in a store,
``longpole report`` writes a build's facts and execution graph into a SQLite
file, and ``longpole query`` reads it with SQL.
"""

from __future__ import annotations

__version__ = "0.0.1.dev0"

__all__ = ["__version__"]
