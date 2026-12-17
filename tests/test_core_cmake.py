"""The core.cmake plugin copies CMake's index and every file the snippets point at."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from longpole.plugins import api, core_cmake


def _write(path: Path, document: object = None) -> None:
    """Write a JSON file, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document if document is not None else {}), encoding="utf-8")


def test_every_referenced_file_is_mirrored_once_and_the_odd_ones_warn(tmp_path: Path) -> None:
    """Content and trace files keep their data-relative paths; bad references only warn."""
    data = tmp_path / "data"
    _write(data / "content" / "cmake-1.json")
    _write(data / "compile-trace" / "a.c-1.json")
    _write(data / "trace" / "trace-1.json")
    _write(data / "configure-1.json", {"cmakeContent": "content/cmake-1.json"})
    _write(data / "generate-1.json", {"cmakeContent": "content/cmake-1.json"})
    _write(
        data / "compile-1.json",
        {"traceFile": "compile-trace/a.c-1.json", "cmakeContent": None},
    )
    _write(data / "compile-2.json", {"traceFile": "compile-trace/gone-1.json"})
    _write(data / "compile-3.json", {"traceFile": "/etc/hostname"})
    _write(data / "compile-4.json", {"traceFile": "../outside.json"})
    _write(
        data / "index-1.json",
        {
            "snippets": [f"{stem}.json" for stem in sorted(p.stem for p in data.glob("*-?.json"))],
            "trace": "trace/trace-1.json",
        },
    )
    _write(tmp_path / "outside.json")

    raw = tmp_path / "raw"
    names = tuple(json.loads((data / "index-1.json").read_text())["snippets"])
    warnings = core_cmake.copy_index(data / "index-1.json", data, raw, snippets=names)

    mirrored = sorted(
        str(path.relative_to(core_cmake.data_dir(raw)))
        for path in core_cmake.data_dir(raw).rglob("*.json")
    )
    assert mirrored == [
        "compile-1.json",
        "compile-2.json",
        "compile-3.json",
        "compile-4.json",
        "compile-trace/a.c-1.json",
        "configure-1.json",
        "content/cmake-1.json",
        "generate-1.json",
        "trace/trace-1.json",
    ]
    assert core_cmake.index_path(raw).is_file()
    assert warnings == (
        "compile-trace/gone-1.json: referenced but missing, not copied",
        "/etc/hostname: not inside the data directory, not copied",
        "../outside.json: not inside the data directory, not copied",
    )
    assert not (tmp_path / "raw" / "outside.json").exists()


def test_a_snippet_name_outside_the_data_directory_fails_the_plugin(tmp_path: Path) -> None:
    """The index's own snippet list gets the same check as the files the snippets name."""
    data = tmp_path / "data"
    _write(tmp_path / "outside.json")
    for name in ("../outside.json", str(tmp_path / "outside.json")):
        _write(data / "index-1.json", {"snippets": [name]})
        with pytest.raises(ValueError, match="not inside the data directory"):
            core_cmake.copy_index(data / "index-1.json", data, tmp_path / "raw", snippets=(name,))
    assert not (tmp_path / "raw" / "outside.json").exists()


def test_the_plugin_object_satisfies_the_api_for_this_longpole() -> None:
    """core.cmake declares the current API version and has the capture hook."""
    assert isinstance(core_cmake.PLUGIN, api.CaptureHook)
    assert core_cmake.PLUGIN.api_version == api.PLUGIN_API_VERSION == 1
    assert core_cmake.PLUGIN.requires == ()
