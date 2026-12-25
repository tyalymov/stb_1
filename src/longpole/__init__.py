"""longpole: build telemetry for CMake.

CMake 4.3 and later can record every configure, compile, link, custom
command and test step of a build. The CMake module, ``include(longpole)``,
asks CMake for those records, ``longpole capture`` keeps them in a store,
``longpole analyze`` answers from the store the question the raw data cannot,
what actually gated this build, and ``longpole export`` renders the report.
"""

from __future__ import annotations

__version__ = "0.0.1.dev0"

__all__ = ["__version__"]
