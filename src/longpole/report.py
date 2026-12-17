"""The report: what ``longpole analyze`` makes out of an enriched run.

``report.json`` holds the run's identity, one section per analyzer, and how
each analyzer ended. Export reads this file and nothing else, so a section must
carry everything a renderer needs. ``docs/report-format.md`` describes the
file; :func:`write_report` and :func:`read_report` are the only code that
touches it.

This module has no graph library in it, so plugins can import it cheaply.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Final

from longpole.enriched import StageLog
from longpole.errors import PluginError, ReportFormatError
from longpole.jsonfields import FieldError, Fields, load_dataclass, load_object
from longpole.model import PluginStatus
from longpole.run import RunHeader

REPORT_FORMAT_VERSION: Final = 1
"""Version of the ``report.json`` layout in ``docs/report-format.md``."""

REPORT_FILE: Final = "report.json"
"""Name of the file inside ``runs/<id>/``."""


@dataclass(frozen=True, kw_only=True)
class Section:
    """What one analyzer found.

    Attributes:
        version: Format version of ``data``, declared by the analyzer. A renderer
            draws the section its own way only if it knows this number.
        data: Plain JSON, shaped as the analyzer's own documentation says.
    """

    version: int
    data: object


@dataclass(frozen=True, kw_only=True)
class Report:
    """The whole of ``report.json``.

    Attributes:
        format_version: :data:`REPORT_FORMAT_VERSION`.
        run: Identity of the run, carried so an exporter can name it and resolve
            paths even when the summary section is missing.
        sections: Analyzer id to its section; a failed analyzer has none.
        assemble: The assemble stage's plugin statuses and warnings, carried
            from ``enriched.json``.
        enrich: The enrich stage's plugin statuses and warnings. Export checks
            an exporter's requirements against these and ``plugins``: the
            report rests on what each plugin wrote in the earlier stages.
        plugins: How each analyze plugin ended.
        warnings: What analyze noticed; every text export shows one line for each.
    """

    format_version: int = REPORT_FORMAT_VERSION
    run: RunHeader
    sections: dict[str, Section]
    assemble: StageLog
    enrich: StageLog
    plugins: tuple[PluginStatus, ...]
    warnings: tuple[str, ...]


class ReportDraft:
    """The sections the analyzers have written so far.

    Each analyzer reaches it through its context, which fixes whose section it
    writes. A section is kept under its writer's id, so a plugin that failed
    can be dropped whole: a report never holds half of an analyzer's output.
    """

    def __init__(self) -> None:
        """Start with no sections."""
        self._sections: dict[str, Section] = {}

    def section(self, plugin_id: str) -> Section | None:
        """The section a plugin wrote, or ``None``."""
        return self._sections.get(plugin_id)

    def sections(self) -> dict[str, Section]:
        """A copy of every section written."""
        return dict(self._sections)

    def set_section(self, plugin_id: str, section: Section) -> None:
        """Take the plugin's section; a plugin has one.

        Raises:
            PluginError: The plugin already wrote its section.
        """
        if plugin_id in self._sections:
            raise PluginError(f"plugin {plugin_id} wrote its report section twice")
        self._sections[plugin_id] = section

    def discard(self, plugin_id: str) -> None:
        """Drop the plugin's section, if it wrote one."""
        self._sections.pop(plugin_id, None)


def section_json(data: object) -> object:
    """Section data as plain JSON: a dataclass becomes its fields, tuples become lists.

    The value goes through ``json`` at once, so what cannot be stored fails
    where the analyzer produced it, not when the report is written.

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
        "run": asdict(report.run),
        "sections": {
            name: {"version": section.version, "data": section.data}
            for name, section in report.sections.items()
        },
        "assemble": asdict(report.assemble),
        "enrich": asdict(report.enrich),
        "plugins": [asdict(item) for item in report.plugins],
        "warnings": report.warnings,
    }


def write_report(directory: Path, report: Report) -> None:
    """Write ``report.json`` into an existing directory.

    Sections are written sorted by id, so the same findings always give the same file.
    """
    text = json.dumps(report_document(report), indent=2, sort_keys=True) + "\n"
    (directory / REPORT_FILE).write_text(text, encoding="utf-8")


def read_report(directory: Path) -> Report:
    """Read ``report.json`` from a run directory.

    Raises:
        FileNotFoundError: The directory has no ``report.json``.
        ReportFormatError: The file is not JSON, has another format version, or
            has a missing field or a field of the wrong type.
    """
    path = directory / REPORT_FILE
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
