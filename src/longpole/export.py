"""Turning a report into text: plugins draw what they know, the rest gets a generic tree.

Export reads the report and nothing else. A format made of sections
(``terminal``, ``markdown``) is put together here: each section in display
order, as drawn by the plugin that claimed it, or else as a key and value tree
of its data, so a section from a plugin the renderer has never heard of still
shows up. A format that is one document (``perfetto``) is written whole by one
plugin.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from typing import Final, cast

from longpole.errors import PluginError
from longpole.model import PluginStatus
from longpole.plugins import engine
from longpole.plugins.api import EXPORT, ExportContext, ExportHook, Plugin
from longpole.report import Report

SECTION_FORMATS: Final = frozenset({"terminal", "markdown"})
"""Formats that are a list of sections; any other format is one document."""

DISPLAY_ORDER: Final[tuple[str, ...]] = (
    "core.summary",
    "core.critical_path",
    "core.utilization",
    "core.sizes",
    "core.tests",
    "core.timeline",
)
"""Sections in the order a text format shows them; the rest follow, by id.

This is presentation only: the built-ins come first because they answer the
first questions about a run, not because they are privileged."""

DEFAULT_LIMIT: Final = 900_000
"""Bytes a Markdown document stays under, leaving room for what surrounds it in a job summary.

This fits a job summary (1 MiB). A check run's text is capped at 65,535 characters, so
the default does not fit one."""

ROW_BUDGETS: Final[tuple[int | None, ...]] = (None, 10, 5, 3, 1, 0)
"""Rows per table to try until the text fits the limit: all of them first, then fewer."""

TRUNCATED_NOTE: Final = "_Tables shortened to fit the size limit; `longpole export` has the rest._"


class ExportDraft:
    """What the export plugins have drawn so far, for one format.

    Each plugin reaches it through its context, which fixes who is drawing,
    so a duplicate can be refused by name and a plugin that failed can be
    dropped whole.
    """

    def __init__(self, format: str, sections: Sequence[str]) -> None:
        """Start empty for ``format``; ``sections`` are the ids the report holds."""
        self._format = format
        self._known = frozenset(sections)
        self._drawn: dict[str, tuple[str, str]] = {}
        self._document: tuple[str, str] | None = None

    def render(self, plugin_id: str, section: str, text: str) -> None:
        """Take the text of one section.

        Raises:
            PluginError: See :meth:`longpole.plugins.api.ExportContext.render`.
        """
        if self._format not in SECTION_FORMATS:
            raise PluginError(
                f"plugin {plugin_id}: {self._format} is one document; use write, not render"
            )
        if section not in self._known:
            raise PluginError(f"plugin {plugin_id}: the report has no section {section}")
        if section in self._drawn:
            raise PluginError(
                f"plugin {plugin_id} drew section {section}, which {self._drawn[section][0]} "
                f"already drew"
            )
        self._drawn[section] = (plugin_id, text)

    def write(self, plugin_id: str, text: str) -> None:
        """Take the whole document.

        Raises:
            PluginError: See :meth:`longpole.plugins.api.ExportContext.write`.
        """
        if self._format in SECTION_FORMATS:
            raise PluginError(
                f"plugin {plugin_id}: {self._format} is made of sections; use render, not write"
            )
        if self._document is not None:
            raise PluginError(
                f"plugin {plugin_id} wrote the {self._format} document, which "
                f"{self._document[0]} already wrote"
            )
        self._document = (plugin_id, text)

    def drawn(self, section: str) -> str | None:
        """The text a plugin gave for the section, or ``None``."""
        entry = self._drawn.get(section)
        return entry[1] if entry else None

    def document(self) -> str | None:
        """The document a plugin wrote, or ``None``."""
        return self._document[1] if self._document else None

    def discard(self, plugin_id: str) -> None:
        """Drop everything the plugin gave, so a failed plugin leaves nothing behind."""
        self._drawn = {k: v for k, v in self._drawn.items() if v[0] != plugin_id}
        if self._document is not None and self._document[0] == plugin_id:
            self._document = None


def export_report(
    report: Report, format: str, plugins: Sequence[Plugin], *, limit_bytes: int = DEFAULT_LIMIT
) -> tuple[str | None, tuple[PluginStatus, ...]]:
    """Render the report in one format with the export plugins.

    ``plugins`` must be in run order and hold the whole selection. Only the
    export plugins that draw ``format`` run and get a status (see
    :class:`longpole.plugins.api.ExportHook`), so another format's plugin
    cannot fail this one. A plugin is skipped, and recorded in the statuses,
    when a plugin it requires failed here or is not recorded ``ok`` by any
    stage the report carries: assemble, enrich or analyze.
    A section format is always produced; a one-document format gives ``None``
    when no plugin wrote the document. Markdown is run again with fewer rows per table until it fits
    ``limit_bytes``.
    """
    if format != "markdown":
        return _export_once(report, format, plugins, rows=None, truncated=False)
    for rows in ROW_BUDGETS[:-1]:
        text, statuses = _export_once(
            report, format, plugins, rows=rows, truncated=rows is not None
        )
        if text is not None and len(text.encode("utf-8")) <= limit_bytes:
            return text, statuses
    return _export_once(report, format, plugins, rows=ROW_BUDGETS[-1], truncated=True)


def _export_once(
    report: Report,
    format: str,
    plugins: Sequence[Plugin],
    *,
    rows: int | None,
    truncated: bool,
) -> tuple[str | None, tuple[PluginStatus, ...]]:
    """One pass of the export stage with a fixed row limit."""
    draft = ExportDraft(format, tuple(report.sections))

    def invoke(plugin: ExportHook) -> tuple[str, ...]:
        context = ExportContext(
            plugin_id=plugin.id, report=report, format=format, rows=rows, _out=draft
        )
        return plugin.export(context)

    prior = engine.prior_states(report.assemble.plugins, report.enrich.plugins, report.plugins)
    drawing = [p for p in plugins if not isinstance(p, ExportHook) or _draws(p, format)]
    statuses = engine.run_stage(EXPORT, drawing, invoke, prior, on_failure=draft.discard)
    if format not in SECTION_FORMATS:
        return draft.document(), statuses
    return _assemble(report, format, draft, rows=rows, truncated=truncated), statuses


def _draws(plugin: ExportHook, format: str) -> bool:
    """Whether the plugin draws ``format``; one that declares no ``formats`` draws all."""
    formats = cast("tuple[str, ...] | None", getattr(plugin, "formats", None))
    return formats is None or format in formats


def _assemble(
    report: Report, format: str, draft: ExportDraft, *, rows: int | None, truncated: bool
) -> str:
    """Put the sections in display order, then a line per analyzer not ok and per warning."""
    parts: list[str] = []
    for section_id in display_order(report.sections):
        text = draft.drawn(section_id)
        if text is None:
            data = report.sections[section_id].data
            text = (tree_markdown if format == "markdown" else tree_terminal)(
                section_id, data, rows
            )
        parts.append(text.rstrip("\n"))
    notes = [
        f"{status.id} {status.status}" + (f": {status.message}" if status.message else "")
        for status in report.plugins
        if status.status != "ok"
    ]
    notes.extend(f"warning: {warning}" for warning in report.warnings)
    if notes:
        parts.append(
            "\n".join(f"- {note}" for note in notes) if format == "markdown" else "\n".join(notes)
        )
    if truncated and format == "markdown":
        parts.append(TRUNCATED_NOTE)
    return "\n\n".join(parts) + "\n"


def display_order(sections: Collection[str]) -> tuple[str, ...]:
    """Section ids in :data:`DISPLAY_ORDER`, then the other ids sorted."""
    known = [section for section in DISPLAY_ORDER if section in sections]
    return (*known, *sorted(section for section in sections if section not in DISPLAY_ORDER))


def tree_terminal(section: str, data: object, rows: int | None) -> str:
    """A section's data as indented ``key: value`` lines under its id."""
    lines = [section]
    for depth, item, text in _tree(data, rows):
        lines.append("  " * (depth + 1) + ("- " if item else "") + text)
    return "\n".join(lines)


def tree_markdown(section: str, data: object, rows: int | None) -> str:
    """A section's data as a collapsed ``<details>`` block holding a nested bullet list."""
    body = ["  " * depth + "- " + text for depth, _, text in _tree(data, rows)]
    return "\n".join([f"<details><summary>{section}</summary>", "", *body, "", "</details>"])


def _tree(data: object, rows: int | None) -> list[tuple[int, bool, str]]:
    """Lines of ``(depth, starts a list item, text)`` for any JSON value.

    A list holds at most ``rows`` entries, and says how many it left out. A
    list of scalars takes one line.
    """
    lines: list[tuple[int, bool, str]] = []
    _walk(data, None, 0, rows, lines)
    return lines


def _walk(
    value: object, key: str | None, depth: int, rows: int | None, out: list[tuple[int, bool, str]]
) -> None:
    """Append the lines of ``value``, labelled ``key`` when it is a dict entry."""
    label = f"{key}: " if key is not None else ""
    if isinstance(value, dict):
        entries = list(cast("dict[str, object]", value).items())
        if not entries:
            out.append((depth, False, f"{label}{{}}"))
            return
        if key is not None:
            out.append((depth, False, f"{key}:"))
            depth += 1
        for name, child in entries:
            _walk(child, name, depth, rows, out)
    elif isinstance(value, list):
        items = list(cast("list[object]", value))
        shown = items if rows is None else items[:rows]
        if all(not isinstance(item, (dict, list)) for item in shown):
            text = ", ".join(_scalar(item) for item in shown)
            if len(shown) < len(items):
                text += f" ... {len(items) - len(shown)} more"
            out.append((depth, False, f"{label}{text or '[]'}"))
            return
        if key is not None:
            out.append((depth, False, f"{key}:"))
            depth += 1
        for item in shown:
            start = len(out)
            _walk(item, None, depth + 1, rows, out)
            first = out[start]
            out[start] = (depth, True, first[2])
        if len(shown) < len(items):
            out.append((depth, False, f"... {len(items) - len(shown)} more"))
    else:
        out.append((depth, False, f"{label}{_scalar(value)}"))


def _scalar(value: object) -> str:
    """A JSON scalar as shown: strings bare, everything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value)
