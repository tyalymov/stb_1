"""Usage: longpole COMMAND [OPTIONS]

Find the long pole in your CMake build. longpole records the instrumentation data CMake 4.3 and
later can write for every configure, compile, link, custom command and test step, and stores what
each hook delivers. The report of a build is a SQLite file that answers SQL: what each step waited
for, and what gated the build.

╭─ Commands ───────────────────────────────────────────────────────────────────────────────────────╮
│ capture      Store what an instrumentation index delivers.                                       │
│ query        Run one SQL statement that only reads on a report, and print its rows.              │
│ report       Build the report database of a build and print its path.                            │
│ store        List the store; 'store prune' deletes from it.                                      │
│ --help (-h)  Display this message and exit.                                                      │
│ --version    Display application version.                                                        │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Parameters ─────────────────────────────────────────────────────────────────────────────────────╮
│ --log-level CHOICE  How much to say on stderr: debug, info, warning (the default) or error.      │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from typing import Annotated, Literal

from cyclopts import App, Parameter
from rich.console import Console

from longpole import __version__
from longpole.commands import (
    capture,
    query,
    report,
    store,
)

log = logging.getLogger(__name__)


app = App(
    name="longpole",
    help=(
        "Find the long pole in your CMake build. longpole records the instrumentation data "
        "CMake 4.3 and later can write for every configure, compile, link, custom command and "
        "test step, and stores what each hook delivers. The report of a build is a SQLite file "
        "that answers SQL: what each step waited for, and what gated the build."
    ),
    version=f"longpole {__version__}",
    # Fixed width, so the help text does not depend on the terminal it is printed to.
    console=Console(width=100),
    # reStructuredText joins the lines of a paragraph, so an option's help
    # wrapped in a docstring is wrapped again to the width, not kept ragged.
    help_format="rst",
    result_action="return_int_as_exit_code_else_zero",
    default_parameter=Parameter(negative="", show_default=False, show_choices=False),
)
app.command(capture.capture)
app.command(query.query)
app.command(report.report)
app.command(store.app)


@app.meta.default
def launcher(
    *tokens: Annotated[str, Parameter(show=False, allow_leading_hyphen=True)],
    log_level: Literal["debug", "info", "warning", "error"] = "warning",
) -> int:
    """Set the log level, then run the command.

    Args:
        *tokens: The command and its arguments.
        log_level: How much to say on stderr: debug, info, warning (the default) or error.
    """
    logging.getLogger("longpole").setLevel(log_level.upper())
    return app(tokens, exit_on_error=False, print_error=False)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and turn every outcome into an exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    init_logging()
    try:
        return app.meta(args, exit_on_error=False, print_error=False)
    except Exception as exc:
        log.error("%s", exc, exc_info=log.isEnabledFor(logging.DEBUG))
        return 1


def init_logging() -> None:
    # Per call, not at import: pytest swaps sys.stderr per test and a handler keeps its stream.
    logger = logging.getLogger("longpole")
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
