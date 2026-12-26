"""``longpole report``: build the report database of a build in the store.

The build is read with the operations that belong with it, and the report is
written to one SQLite file that ``longpole query`` and any SQLite client read.
Its path is the one line on standard output, so a script can pass it on:

    $ longpole report .longpole --output build/report.db
    build/report.db
    $ longpole query build/report.db "SELECT build, cmake_version FROM meta"

A store without a build still gets a report: ``meta.build`` is NULL and a
``store`` warning says why, so a CI job that recorded nothing does not fail.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import records
from longpole.output import stderr, stdout
from longpole.pipeline import write_report
from longpole.plugins import registry
from longpole.store import Store

PluginMasks = Annotated[
    str,
    Parameter(
        name="--plugins",
        help=(
            "plugins to run besides the core, comma-separated glob masks; -mask excludes "
            "(default: none); write --plugins=MASKS when the list starts with -"
        ),
    ),
]
"""``--plugins MASKS``; see :mod:`longpole.plugins.masks` for how the masks are read."""


def report(
    store: Path,
    /,
    *,
    build: str = "latest",
    plugins: PluginMasks = "",
    output: Path = Path("report.db"),
) -> int:
    """Build the report database of a build and print its path.

    Take the build that --build names, the newest by default, with the
    configure of its configure key and the test run and install that followed
    it, and write the facts, the execution graph of the core and of the
    selected plugins, and the waits into one SQLite file. An existing file is
    replaced; a failure of the core leaves it as it was. A plugin that fails
    leaves nothing in the report but its status, gets one line on standard
    error, and makes the exit code 1. A store without a build gives a report
    that says so, and exit code 0.

    Args:
        store: Store to read the build from.
        build: Build to report: latest (the default), latest~N, label:<name>, its id
            or a prefix of its UTC start.
        plugins: Plugins to run besides the core, as comma-separated glob masks.
        output: Report file to write, replaced if it exists (default: ./report.db).

    Raises:
        UsageError: A mask is malformed or names the core.
        UnknownReferenceError: ``--build`` names no single build.
        PluginError: A selected plugin cannot be loaded; nothing is written.
        SnippetFormatError: A snippet of the build's operations cannot be read;
            nothing is written.
        StoreFormatError: A manifest of the build's operations is malformed.
        OSError: The report cannot be written.
    """
    chosen = registry.select(plugins)
    where = Store(store)
    run = records.load(where, where.find_build(build))
    statuses = write_report(run, chosen, output)
    failed = [status for status in statuses if status.status != "ok"]
    stdout(str(output))
    for status in failed:
        stderr(f"longpole: {status.id} {status.status}: {status.message}")
    return 1 if failed else 0
