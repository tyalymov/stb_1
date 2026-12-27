from __future__ import annotations

import logging
from pathlib import Path

from longpole import records
from longpole.output import stdout
from longpole.pipeline import write_report
from longpole.plugins import registry
from longpole.store import Store

log = logging.getLogger(__name__)


def report(
    store: Path,
    /,
    *,
    build: str = "latest",
    plugin: tuple[str, ...] = (),
    output: Path = Path("report.db"),
) -> int:
    """Build the report database of a build and print its path.

    An existing file is replaced; a failure of the core leaves it as it was. A selected plugin
    that cannot be loaded stops the command with exit code 1 and leaves the file as it was. A plugin
    whose hook fails is rolled back, its status goes in the report, which is still written, and the
    command logs an ERROR and exits with 1. A store
    without a build gives a report with ``meta.build`` NULL, a ``store`` warning and exit code 0,
    so a CI job that recorded nothing does not fail.

    Args:
        store: Store to read the build from.
        build: Build to report: latest (the default), latest~N, label:<name>, its id
            or a prefix of its UTC start.
        plugin: Plugin to run besides the core; may be repeated.
        output: Report file to write, replaced if it exists (default: ./report.db).
    """
    chosen = registry.select(plugin)
    where = Store(store)
    run = records.load(where, where.find_build(build))
    statuses = write_report(run, chosen, output)
    failed = [status for status in statuses if status.status != "ok"]
    stdout(str(output))
    for status in failed:
        log.error("%s %s: %s", status.id, status.status, status.message)
    return 1 if failed else 0
