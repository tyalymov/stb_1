"""Write a capture and read it back, in the layout ``docs/dump-format.md`` fixes.

A dump is a directory named after the capture id with two things in it:
``manifest.json``, what the callback knew at capture time, and ``raw/``,
what each capture plugin stored. CMake's own files, the index, every
snippet it listed and, after a configure, the File API reply, are
``raw/core.cmake/``. Steps, graph, toolchains and the host description are
parsed out of there on every read, so the callback never parses anything
that could fail while CMake is about to delete the originals, and a dump
written today reads with whatever a later longpole knows about the data.
"""

from __future__ import annotations

import json
import shutil
import tarfile
from dataclasses import asdict
from pathlib import Path
from typing import cast, get_args

import zstandard

from longpole.cmake import fileapi, snippets
from longpole.errors import DumpFormatError
from longpole.jsonfields import FieldError, Fields, load_object
from longpole.model import (
    DUMP_FORMAT_VERSION,
    Capture,
    Environment,
    Manifest,
    PluginState,
    PluginStatus,
)
from longpole.plugins import core_cmake

MANIFEST = "manifest.json"

ARCHIVE_SUFFIX = ".tar.zst"
"""Dumps travel as zstd-compressed tarballs: one directory, named after the capture."""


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
    raw = core_cmake.raw_dir(directory)
    return snippets.read_index(
        core_cmake.index_path(raw), data_dir=core_cmake.data_dir(raw), validate_schema=False
    )


def core_cmake_problem(manifest: Manifest) -> str | None:
    """Why the capture has no usable CMake files, or ``None`` when ``core.cmake`` was fine.

    A manifest with no ``core.cmake`` entry is taken as fine: the entry is
    what says otherwise.
    """
    for plugin in manifest.plugins:
        if plugin.id == core_cmake.ID and plugin.status != "ok":
            detail = f": {plugin.message}" if plugin.message else ""
            return f"{plugin.id} {plugin.status}{detail}"
    return None


def reply_dir(directory: Path) -> Path:
    """Where a dump keeps its copy of the File API reply, existing or not."""
    return core_cmake.reply_dir(core_cmake.raw_dir(directory))


def read_capture(directory: Path, *, reply_from: Path | None = None) -> Capture:
    """Parse a dump into a capture.

    The schema check is off here on purpose: data from a CMake newer than
    this longpole has fields the vendored schema forbids, and the point of
    keeping raw files is that such a dump still reads, unknown fields landing
    in ``Step.extra``.

    Raises:
        FileNotFoundError: The manifest, the index or a listed snippet is missing.
        DumpFormatError: The manifest is malformed, or says ``core.cmake`` did
            not store its files.
        IndexFormatError: The index is not v1 data.
        SnippetFormatError: A snippet is not v1 data.
        FileApiError: The reply exists but cannot be read.
    """
    manifest = read_manifest(directory)
    problem = core_cmake_problem(manifest)
    if problem is not None:
        raise DumpFormatError(f"capture {directory}: {problem}")
    index = read_index(directory)
    steps = snippets.read_steps(index, validate_schema=False)
    own = reply_dir(directory)
    source = own if own.is_dir() else reply_from
    reply = fileapi.read_reply(source) if source is not None else None
    return Capture(
        capture_id=directory.name,
        manifest=manifest,
        data_version=index.version,
        steps=steps,
        graph=fileapi.graph_from_reply(reply) if reply is not None else None,
        toolchains=fileapi.toolchains_from_reply(reply) if reply is not None else (),
        system=index.system,
    )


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
        plugins=tuple(_plugin_status(item) for item in fields.objects("plugins")),
    )


def _plugin_status(fields: Fields) -> PluginStatus:
    """Rebuild a :class:`~longpole.model.PluginStatus`.

    Raises:
        FieldError: A field is missing or has the wrong type or value.
    """
    status = fields.string("status")
    if status not in get_args(PluginState):
        raise FieldError(f"field 'status' must be one of {get_args(PluginState)}, got {status!r}")
    return PluginStatus(
        id=fields.string("id"),
        version=fields.string("version"),
        status=cast(PluginState, status),
        elapsed_ms=fields.integer("elapsed_ms"),
        message=fields.optional_string("message"),
        warnings=fields.strings("warnings"),
    )


def _environment(fields: Fields) -> Environment:
    """Rebuild an :class:`~longpole.model.Environment`.

    Raises:
        FieldError: A field has the wrong type.
    """
    ccache = fields.optional_object("ccache")
    return Environment(
        cmake_version=fields.optional_string("cmake_version"),
        generator=fields.optional_string("generator"),
        cpu_count=fields.optional_int("cpu_count"),
        ccache={key: str(value) for key, value in ccache.items()} if ccache is not None else None,
    )


def pack(directory: Path, archive: Path) -> Path:
    """Compress a dump directory into a ``.tar.zst`` archive.

    The archive holds a single top-level directory named like ``directory``
    (the capture id), so unpacking next to other captures cannot collide with them.
    Parent directories of ``archive`` are created. An existing file at
    ``archive`` is replaced.

    Raises:
        FileNotFoundError: ``directory`` has no ``manifest.json``.
        OSError: The archive cannot be written.
    """
    if not (directory / MANIFEST).is_file():
        raise FileNotFoundError(f"{directory} is not a capture: no {MANIFEST}")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with (
        archive.open("wb") as raw,
        zstandard.ZstdCompressor().stream_writer(raw) as compressed,
        tarfile.open(fileobj=compressed, mode="w|") as tar,
    ):
        tar.add(directory, arcname=directory.name)
    return archive


def unpack(archive: Path, destination: Path) -> Path:
    """Extract a ``.tar.zst`` dump archive into ``destination``.

    The archive is unpacked into a staging directory first and checked to
    hold exactly one dump; only then is that dump moved to
    ``destination / <capture_id>``. ``destination`` may already contain other
    dumps. Member paths that would escape the staging directory are rejected
    by tarfile's ``data`` filter.

    Raises:
        FileNotFoundError: ``archive`` does not exist.
        FileExistsError: ``destination`` already has a dump with that capture id.
        DumpFormatError: The file is not a zstd tarball, or it does not hold
            exactly one directory with a ``manifest.json``.
    """
    destination.mkdir(parents=True, exist_ok=True)
    staging = destination / f".unpack-{archive.stem}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    try:
        with (
            archive.open("rb") as raw,
            zstandard.ZstdDecompressor().stream_reader(raw) as plain,
            tarfile.open(fileobj=plain, mode="r|") as tar,
        ):
            tar.extractall(staging, filter="data")
        extracted = [path for path in staging.iterdir() if (path / MANIFEST).is_file()]
        if len(extracted) != 1:
            raise DumpFormatError(
                f"{archive} must contain exactly one capture, found {len(extracted)}"
            )
        final = destination / extracted[0].name
        if final.exists():
            raise FileExistsError(f"{final} already exists")
        extracted[0].rename(final)
    except (zstandard.ZstdError, tarfile.TarError) as exc:
        raise DumpFormatError(f"{archive} is not a capture archive: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return final
