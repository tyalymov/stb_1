"""The e2e compiler launcher: which step sleeps how long, and that it becomes the command."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.e2e import launcher
from tests.e2e.launcher import sleep_for
from tests.support.text import normalize

TABLE = {"gen_a.c.o": 100, "app": 250}
OBJECT = "CMakeFiles/a.dir/gen_a.c.o"


@pytest.mark.parametrize(
    ("argv", "seconds"),
    [
        pytest.param(["cc", "-c", "gen_a.c", "-o", OBJECT], 0.1, id="separate"),
        pytest.param(["cc", "-c", "gen_a.c", f"-o{OBJECT}"], 0.1, id="glued"),
        pytest.param(["cc", "main.o", "-o", "/abs/build/app", "-lm"], 0.25, id="link"),
        pytest.param(["cc", "-c", "other.c", "-o", "other.c.o"], 0.0, id="not-in-table"),
        pytest.param(["cc", "-E", "gen_a.c"], 0.0, id="no-output"),
        pytest.param(["cc", "-c", "gen_a.c", "-o"], 0.0, id="dangling-o"),
    ],
)
def test_sleep_for_looks_up_the_file_name_of_the_output(argv: list[str], seconds: float) -> None:
    """Only the file name of ``-o`` counts; the table holds milliseconds."""
    assert sleep_for(TABLE, argv) == seconds


def test_without_a_command_the_launcher_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing to run is one line on stderr and exit code 1."""
    assert launcher.main([str(tmp_path / "sleep.json")]) == 1
    assert normalize(capsys.readouterr().err) == "launcher.py: no command to run"


def test_the_launcher_sleeps_then_becomes_the_command(tmp_path: Path) -> None:
    """The command runs with its own arguments after the sleep, and its exit code comes back.

    A subprocess because the launcher replaces its own process and runs as ``python -S``.
    """
    table = tmp_path / "sleep.json"
    table.write_text(json.dumps({"out.o": 300}), encoding="utf-8")
    output = tmp_path / "out.o"
    write_then_exit_3 = "import sys; open(sys.argv[2], 'w').write('built'); sys.exit(3)"
    command = [sys.executable, "-c", write_then_exit_3, "-o", str(output)]

    started = time.monotonic()
    finished = subprocess.run(
        [sys.executable, "-S", launcher.__file__, str(table), *command], check=False
    )

    assert time.monotonic() - started >= 0.3
    assert finished.returncode == 3
    assert output.read_text(encoding="utf-8") == "built"
