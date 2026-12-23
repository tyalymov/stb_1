"""The report: what ``longpole analyze`` finds in one build.

``report.json`` names the build, holds the sections the core's analysis
wrote, and one status per selected plugin. Export reads this file and nothing
else, so a section must carry everything a renderer needs.
``docs/report-format.md`` describes the file; :func:`write_report` and
:func:`read_report` are the only code that touches it.

This module has no graph library in it, so plugins can import it cheaply.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Final

from longpole.errors import ReportFormatError
from longpole.jsonfields import FieldError, Fields, load_dataclass, load_object
from longpole.model import BuildHeader, PluginStatus

REPORT_FORMAT_VERSION: Final = 1
"""Version of the ``report.json`` layout in ``docs/report-format.md``."""

REPORT_FILE: Final = "report.json"
"""Name of the report file in its folder of the store."""


@dataclass(frozen=True, kw_only=True)
class Section:
    """What one core step or plugin found.

    Attributes:
        version: Format version of ``data``, declared by its writer. A renderer
            draws the section its own way only if it knows this number.
        data: Plain JSON, shaped as its writer's documentation says.
    """

    version: int
    data: object


@dataclass(frozen=True, kw_only=True)
class Report:
    """The whole of ``report.json``.

    Attributes:
        format_version: :data:`REPORT_FORMAT_VERSION`.
        header: The build, carried so an exporter can name it and resolve paths
            even when the summary section is missing.
        sections: Section id to its section, each under a ``core.*`` id; plugins
            write none.
        plugins: How each selected plugin with the enrich hook ended, one status
            per plugin; the core is not a plugin and is not listed. Text exports
            show a line for each one that did not end ``ok``.
        warnings: What analyze noticed, the core's steps included; every text
            export shows one line for each.
    """

    format_version: int = REPORT_FORMAT_VERSION
    header: BuildHeader
    sections: dict[str, Section]
    plugins: tuple[PluginStatus, ...]
    warnings: tuple[str, ...]


def section_json(data: object) -> object:
    """Section data as plain JSON: a dataclass becomes its fields, tuples become lists.

    The value goes through ``json`` at once, so what cannot be stored fails
    where it was produced, not when the report is written.

    Raises:
        TypeError: The data holds something JSON cannot carry.
        ValueError: The data holds a number JSON cannot carry (``nan``, ``inf``).
    """
    return json.loads(json.dumps(data, default=_plain, allow_nan=False))


def _plain(value: object) -> object:
    """A dataclass nested anywhere in section data, as its fields."""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"{type(value).__name__} is not JSON-serialisable")


def report_document(report: Report) -> dict[str, object]:
    """The report as the JSON document ``report.json`` holds."""
    return {
        "format_version": report.format_version,
        "header": asdict(report.header),
        "sections": {
            name: {"version": section.version, "data": section.data}
            for name, section in report.sections.items()
        },
        "plugins": [asdict(item) for item in report.plugins],
        "warnings": report.warnings,
    }


def write_report(path: Path, report: Report) -> None:
    """Write ``report.json`` to ``path`` in an existing folder, replacing an earlier file.

    The text goes to a temporary file in the same folder that is then renamed, so a
    reader never sees half a report. Sections are written sorted by id, so the same
    findings always give the same file.

    Raises:
        OSError: The file cannot be written; an earlier report is left as it was.
    """
    text = json.dumps(report_document(report), indent=2, sort_keys=True) + "\n"
    # Unique, so two analyses of one build cannot write into each other's file. Not
    # mkstemp: its file is private (0600), and the rename would keep that mode.
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def read_report(path: Path) -> Report:
    """Read a ``report.json``.

    Raises:
        FileNotFoundError: There is no file at ``path``.
        ReportFormatError: The file is not JSON, has another format version, or
            has a missing field or a field of the wrong type.
    """
    try:
        document = load_object(path)
        version = Fields(document).integer("format_version")
        if version != REPORT_FORMAT_VERSION:
            raise ReportFormatError(
                f"{path}: format version {version}, this longpole reads {REPORT_FORMAT_VERSION}"
            )
        return load_dataclass(Report, document)
    except FieldError as exc:
        raise ReportFormatError(f"{path}: {exc}") from exc
