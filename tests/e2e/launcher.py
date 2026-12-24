"""Sleep before a compile or link, then become the real command.

The e2e tests set this as CMake's compiler and linker launcher, so each step
takes a time the project chose and the critical path does not depend on how
fast the machine compiles. It runs as `python -S`, so it uses the standard
library only.

Usage:
    python -S launcher.py SLEEP_JSON COMMAND [ARG...]

SLEEP_JSON maps the file name of an output to milliseconds, for example
{"gen_a.c.o": 100}. The output is the value of `-o` in COMMAND, written as
`-o FILE` or `-oFILE`; a command whose output is not in the table does not
sleep. On success the process is replaced by COMMAND, so its exit code is
COMMAND's.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path


def sleep_for(table: Mapping[str, float], argv: Sequence[str]) -> float:
    """Seconds to sleep before ``argv``: the table's milliseconds for its ``-o`` file name, or 0."""
    output: str | None = None
    for index, arg in enumerate(argv):
        if arg == "-o" and index + 1 < len(argv):
            output = argv[index + 1]
        elif arg.startswith("-o") and arg != "-o":
            output = arg[2:]
    if output is None:
        return 0.0
    return table.get(Path(output).name, 0) / 1000


def main(argv: Sequence[str]) -> int:
    """Sleep, then replace this process with the command; returns only on a failure."""
    parser = argparse.ArgumentParser(prog="launcher.py")
    parser.add_argument("table", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    try:
        arguments = parser.parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 1
    table: Path = arguments.table
    command: list[str] = arguments.command
    if not command:
        sys.stderr.write("launcher.py: no command to run\n")
        return 1
    try:
        time.sleep(sleep_for(json.loads(table.read_text("utf-8")), command))
        os.execvp(command[0], command)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"launcher.py: {error}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
