"""Write a capture and read its manifest and index, in the layout ``docs/dump-format.md`` fixes.

A dump is a directory named after the capture id with two things in it:
``manifest.json``, what the callback knew at capture time, and
``raw/core.cmake/``, CMake's own files: the index, every snippet it listed
and, after a configure, the File API reply (:mod:`longpole.capture` writes
them). ``assemble`` parses them, so the callback never parses anything that
could fail while CMake is about to delete the originals, and a dump written
today reads with whatever a later longpole knows about the data.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from longpole import capture
from longpole.cmake import snippets
from longpole.errors import DumpFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import DUMP_FORMAT_VERSION, Environment, Manifest

MANIFEST = "manifest.json"


def write_manifest(directory: Path, manifest: Manifest) -> None:
    """Write ``manifest.json``, the last file of a dump: a directory that has one is complete.

    Raises:
        OSError: The file cannot be written.
    """
    _write_json(directory / MANIFEST, asdict(manifest))


def read_manifest(directory: Path) -> Manifest:
    """Read a dump's manifest.

    Raises:
        FileNotFoundError: ``manifest.json`` is missing.
        DumpFormatError: The file is not the JSON the format promises, a
            field has the wrong type, or the capture is of another format.
    """
    try:
        fields = Fields(load_object(directory / MANIFEST))
        found = fields.integer("format_version")
        if found != DUMP_FORMAT_VERSION:
            raise DumpFormatError(
                f"capture {directory} is format {found}; "
                f"this longpole reads format {DUMP_FORMAT_VERSION}"
            )
        return _manifest(fields)
    except FieldError as exc:
        raise DumpFormatError(f"capture {directory}: {exc}") from exc


def read_index(directory: Path) -> snippets.Index:
    """Read the copied index, with snippet paths pointing into the dump.

    Raises:
        FileNotFoundError: ``raw/core.cmake/index.json`` is missing.
        IndexFormatError: The index is not v1 data.
    """
    raw = capture.raw_dir(directory)
    return snippets.read_index(
        capture.index_path(raw), data_dir=capture.data_dir(raw), validate_schema=False
    )


def reply_dir(directory: Path) -> Path:
    """Where a dump keeps its copy of the File API reply, existing or not."""
    return capture.reply_dir(capture.raw_dir(directory))


def _write_json(path: Path, document: object) -> None:
    """Write one JSON document with stable key order."""
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _manifest(fields: Fields) -> Manifest:
    """Rebuild a :class:`~longpole.model.Manifest`.

    Raises:
        FieldError: A field is missing or has the wrong type.
    """
    return Manifest(
        format_version=fields.integer("format_version"),
        tool_version=fields.string("tool_version"),
        hook=fields.string("hook"),
        build_dir=fields.string("build_dir"),
        environment=_environment(fields.object("environment")),
        labels=fields.strings("labels"),
        warnings=fields.strings("warnings"),
    )


def _environment(fields: Fields) -> Environment:
    """Rebuild an :class:`~longpole.model.Environment`.

    Raises:
        FieldError: A field has the wrong type.
    """
    return Environment(
        cmake_version=fields.optional_string("cmake_version"),
        generator=fields.optional_string("generator"),
    )
