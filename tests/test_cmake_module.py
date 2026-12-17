"""`longpole cmake-module` and the protocol check `capture` makes for a CMake module."""

from __future__ import annotations

from pathlib import Path

import pytest

from longpole.cli import main
from longpole.commands.cmake_module import MODULE_PROTOCOL


def test_protocol_flag_prints_the_number_alone(capsys: pytest.CaptureFixture[str]) -> None:
    """The module compares this line with its own number, so it holds nothing else."""
    assert main(["cmake-module", "--protocol"]) == 0
    assert capsys.readouterr().out == f"{MODULE_PROTOCOL}\n"


def test_capture_from_a_module_of_another_protocol_stores_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal comes before the index is read, and names the command that writes the module."""
    store = tmp_path / "store"
    index = tmp_path / "missing-index.json"
    other = MODULE_PROTOCOL + 1

    code = main(["capture", str(index), "--store", str(store), "--module-protocol", str(other)])

    err = capsys.readouterr().err
    assert code == 1
    assert f"module protocol {other} in the callback" in err
    assert "longpole cmake-module > cmake/longpole.cmake" in err
    assert not store.exists()
