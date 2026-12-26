"""The entry point: parsing, exit codes, logging and the help text."""

from __future__ import annotations

import importlib.metadata
import logging
from collections.abc import Callable, Iterator

import pytest

from longpole import __version__, cli
from longpole.cli import main
from longpole.errors import LongpoleError
from tests.support.text import normalize

Register = Callable[[Callable[..., int]], None]


@pytest.fixture
def register() -> Iterator[Register]:
    """Let a test add commands to the app; they are removed again on teardown.

    Yields:
        A function that registers one command; its name is the command word.
    """
    added: list[str] = []

    def add(command: Callable[..., int]) -> None:
        cli.app.command(command)
        added.append(command.__name__)

    yield add
    for name in added:
        del cli.app[name]


def test_help_prints_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    """`--help` goes to stdout, ends with exit code 0, and is the module docstring of cli.py."""
    assert main(["--help"]) == 0
    captured = capsys.readouterr()
    assert normalize(captured.out) == normalize(cli.__doc__ or "")
    assert captured.err == ""


def test_command_help_lists_its_own_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    """`longpole <command> --help` describes that command's arguments and returns 0."""
    assert main(["report", "--help"]) == 0
    out = normalize(capsys.readouterr().out)
    assert "Usage: longpole report" in out
    assert "--build STR" in out
    assert "--plugin STR" in out


def test_a_command_with_actions_lists_them(capsys: pytest.CaptureFixture[str]) -> None:
    """`longpole store --help` names its actions next to the options of the bare command."""
    assert main(["store", "--help"]) == 0
    out = normalize(capsys.readouterr().out)
    assert "Usage: longpole store" in out
    assert "prune Delete what is older than an age." in out
    assert "STORE" in out


def test_version_prints_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    """`--version` prints `longpole <version>` and exits 0."""
    assert main(["--version"]) == 0
    assert normalize(capsys.readouterr().out) == f"longpole {__version__}"


def test_bare_program_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    """No command means the help on stdout and exit code 0, like `--help`."""
    assert main([]) == 0
    captured = capsys.readouterr()
    assert normalize(captured.out) == normalize(cli.__doc__ or "")
    assert captured.err == ""


def test_unknown_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    """A word that is not a command is reported with the list of commands."""
    assert main(["frobnicate"]) == 1
    err = normalize(capsys.readouterr().err)
    assert 'Unknown command "frobnicate"' in err
    assert "capture, query, report, store" in err


def test_bad_log_level_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    """`--log-level` accepts only the four known names."""
    assert main(["--log-level", "loud", "report"]) == 1
    assert '"loud" for --log-level' in normalize(capsys.readouterr().err)


def test_failure_is_logged_once_and_exits_1(
    register: Register, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error is one line on stderr, nothing on stdout, exit code 1."""

    def fail() -> int:
        raise LongpoleError("the disk is on fire")

    register(fail)
    assert main(["fail"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert normalize(captured.err) == "ERROR: the disk is on fire"


def test_unexpected_exception_shows_the_stack_only_at_debug(
    register: Register, capsys: pytest.CaptureFixture[str]
) -> None:
    """A bug is the same one line by default; --log-level debug adds the traceback."""

    def explode() -> int:
        raise ZeroDivisionError("boom")

    register(explode)
    assert main(["explode"]) == 1
    assert normalize(capsys.readouterr().err) == "ERROR: boom"
    assert main(["--log-level", "debug", "explode"]) == 1
    err = normalize(capsys.readouterr().err)
    assert err.startswith("ERROR: boom")
    assert "ZeroDivisionError: boom" in err


def test_log_level_controls_what_reaches_stderr(
    register: Register, capsys: pytest.CaptureFixture[str]
) -> None:
    """Debug records show up only when asked for; the handler follows the current stderr."""
    log = logging.getLogger("longpole.test")

    def chatty() -> int:
        log.debug("whisper")
        log.warning("shout")
        return 0

    register(chatty)
    assert main(["chatty"]) == 0
    assert normalize(capsys.readouterr().err) == "WARNING: shout"
    assert main(["--log-level", "debug", "chatty"]) == 0
    assert normalize(capsys.readouterr().err) == "DEBUG: whisper WARNING: shout"


def test_version_matches_installed_metadata() -> None:
    """The version in code is the version the package declares to installers."""
    assert __version__ == importlib.metadata.version("longpole")
