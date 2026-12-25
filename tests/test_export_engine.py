"""How a report becomes text: claimed sections, the generic tree, and the size budget."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import cast

import pytest

from longpole.export import (
    DISPLAY_ORDER,
    TRUNCATED_NOTE,
    display_order,
    export_report,
    tree_markdown,
    tree_terminal,
)
from longpole.model import PluginStatus
from longpole.plugins.api import ExportContext, Plugin
from longpole.report import Report, Section
from tests.support.reports import report_of, sample_run
from tests.support.runs import analysed, command, run_of
from tests.support.text import normalize


@dataclass
class Exporter:
    """A plugin whose export hook is a function of the test."""

    id: str
    on_export: Callable[[ExportContext], object]
    version: str = "1"
    api_version: int = 1
    calls: list[int | None] = field(default_factory=lambda: [])

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Remember the row limit of the call, then run the test's body."""
        self.calls.append(ctx.rows)
        self.on_export(ctx)
        return ()


def _report(**sections: object) -> Report:
    base = report_of(sample_run())
    return replace(
        base,
        sections={name: Section(version=1, data=data) for name, data in sections.items()},
        plugins=(),
    )


def _export(
    report: Report, format: str, *plugins: Exporter
) -> tuple[str | None, list[PluginStatus]]:
    text, statuses = export_report(report, format, cast("tuple[Plugin, ...]", plugins))
    return text, list(statuses)


def test_a_claimed_section_is_drawn_by_its_plugin_and_the_rest_get_a_tree() -> None:
    """The plugin's text stands in for the tree; an unclaimed section is not lost."""
    report = _report(**{"acme.a": {"n": 1}, "acme.b": {"n": 2}})

    def draw(ctx: ExportContext) -> None:
        if ctx.format == "terminal":
            ctx.render("acme.a", "ACME A, drawn")

    text, statuses = _export(report, "terminal", Exporter("acme.draw", draw))
    assert normalize(text or "") == "ACME A, drawn acme.b n: 2"
    assert [s.status for s in statuses] == ["ok"]


def test_sections_come_in_display_order_then_by_id() -> None:
    """Core sections first in the fixed order, other ids sorted after them."""
    names = ["zeta.x", "core.tests", "acme.y", "core.summary", "core.timeline"]
    assert display_order(names) == (
        "core.summary",
        "core.tests",
        "core.timeline",
        "acme.y",
        "zeta.x",
    )
    assert set(DISPLAY_ORDER) >= {"core.summary", "core.timeline"}


def test_a_duplicate_render_is_refused_and_the_failed_plugin_leaves_nothing() -> None:
    """The second drawer fails by name; its text does not replace the first one's."""
    report = _report(**{"acme.a": {"n": 1}})
    first = Exporter("acme.one", lambda ctx: ctx.render("acme.a", "ONE"))
    second = Exporter("acme.two", lambda ctx: ctx.render("acme.a", "TWO"))

    text, statuses = _export(report, "terminal", first, second)
    assert normalize(text or "") == "ONE"
    assert [(s.id, s.status) for s in statuses] == [("acme.one", "ok"), ("acme.two", "failed")]
    assert "acme.one already drew" in normalize(statuses[1].message or "")


def test_a_plugin_that_fails_after_rendering_loses_its_text() -> None:
    """Half of a plugin's output is never kept."""
    report = _report(**{"acme.a": {"n": 1}})

    def broken(ctx: ExportContext) -> None:
        ctx.render("acme.a", "HALF")
        raise RuntimeError("boom")

    text, statuses = _export(report, "terminal", Exporter("acme.broken", broken))
    assert normalize(text or "") == "acme.a n: 1"
    assert statuses[0].status == "failed"


def test_an_unknown_section_cannot_be_rendered() -> None:
    """A plugin may only draw what the report holds."""
    report = _report(**{"acme.a": {"n": 0}})
    _, statuses = _export(report, "terminal", Exporter("acme.x", lambda c: c.render("acme.zz", "")))
    assert statuses[0].status == "failed"
    assert "no section acme.zz" in normalize(statuses[0].message or "")


def test_write_is_refused_for_a_section_format_and_render_for_a_document() -> None:
    """Each kind of format has one way to give text."""
    report = _report(**{"acme.a": {"n": 0}})
    _, statuses = _export(report, "terminal", Exporter("acme.w", lambda c: c.write("x")))
    assert "is made of sections; use render" in normalize(statuses[0].message or "")
    text, statuses = _export(
        report, "perfetto", Exporter("acme.r", lambda c: c.render("acme.a", "x"))
    )
    assert text is None
    assert "is one document; use write" in normalize(statuses[0].message or "")


def test_a_document_format_gives_what_was_written_once() -> None:
    """The text is the document as written; a second writer fails."""
    report = _report()
    ok = Exporter("acme.doc", lambda c: c.write("{}"))
    dup = Exporter("acme.dup", lambda c: c.write("[]"))
    text, statuses = _export(report, "perfetto", ok, dup)
    # A document is the exporter's text as written, so it is compared exactly.
    assert text == "{}"
    assert [s.status for s in statuses] == ["ok", "failed"]


def test_a_failed_analyzer_gets_one_line() -> None:
    """The reader sees that a section is missing and why."""
    report = replace(
        _report(**{"acme.a": {"n": 1}}),
        plugins=(
            PluginStatus(id="acme.a", version="1", status="ok", elapsed_ms=1),
            PluginStatus(
                id="acme.b", version="1", status="failed", elapsed_ms=1, message="KeyError: 'x'"
            ),
        ),
    )
    text, _ = _export(report, "terminal")
    assert normalize(text or "") == "acme.a n: 1 acme.b failed: KeyError: 'x'"
    markdown, _ = _export(report, "markdown")
    # A Markdown bullet starts its own line.
    assert markdown is not None and markdown.splitlines()[-1] == "- acme.b failed: KeyError: 'x'"


def test_report_warnings_get_one_line_each() -> None:
    """What analyze noticed is shown after the sections, next to the not-ok lines."""
    report = replace(_report(**{"acme.a": {"n": 1}}), warnings=("one thing", "another"))
    text, _ = _export(report, "terminal")
    assert normalize(text or "") == "acme.a n: 1 warning: one thing warning: another"
    markdown, _ = _export(report, "markdown")
    # One line each: in Markdown each warning is a bullet that starts its own line.
    assert markdown is not None
    assert markdown.splitlines()[-2:] == ["- warning: one thing", "- warning: another"]


def test_a_core_warning_is_shown_after_the_runs_with_the_name_of_its_step() -> None:
    """A compile with no target makes the graph step warn; the text says ``graph:``."""
    run = replace(
        run_of(command("build:1", "compile", source="a.c")), warnings=("tests not listed",)
    )
    report = analysed(run).report
    listed, graph = report.warnings
    assert listed == "tests not listed"
    graph = normalize(graph)
    assert graph.startswith("graph: build:1:")
    text, _ = _export(report, "terminal")
    assert normalize(text or "").endswith(f"warning: tests not listed warning: {graph}")


def test_a_plugin_that_does_not_know_the_version_leaves_the_tree() -> None:
    """The version rule is the plugin's: it declines, and the section is shown as data."""
    report = replace(_report(), sections={"acme.a": Section(version=9, data={"n": 1})})

    def draw(ctx: ExportContext) -> None:
        section = ctx.section("acme.a")
        if section is not None and section.version == 1:
            ctx.render("acme.a", "KNOWN")

    text, _ = _export(report, "terminal", Exporter("acme.draw", draw))
    assert normalize(text or "") == "acme.a n: 1"


def test_an_exporter_runs_whatever_the_report_says_about_the_enrich_plugins() -> None:
    """Nothing is skipped in export: a failed enrich plugin is shown, not a reason to stop."""
    report = replace(
        _report(),
        plugins=(PluginStatus(id="acme.a", version="1", status="failed", elapsed_ms=1),),
    )
    exporter = Exporter("acme.draw", lambda c: c.write("{}"))
    text, statuses = _export(report, "perfetto", exporter)
    # A document is the exporter's text as written, so it is compared exactly.
    assert text == "{}"
    assert [(s.id, s.status) for s in statuses] == [("acme.draw", "ok")]
    assert exporter.calls == [None]


def test_exporters_run_in_id_order_whatever_order_they_come_in() -> None:
    """The order decides who draws a section first, so it does not depend on the caller."""
    report = _report(**{"acme.a": {"n": 1}})
    later = Exporter("acme.zz", lambda ctx: ctx.render("acme.a", "ZZ"))
    first = Exporter("acme.aa", lambda ctx: ctx.render("acme.a", "AA"))
    text, statuses = _export(report, "terminal", later, first)
    assert normalize(text or "") == "AA"
    assert [(s.id, s.status) for s in statuses] == [("acme.aa", "ok"), ("acme.zz", "failed")]


@dataclass
class _AnalyzerStub:
    """A plugin with no export hook, part of the selection export is given."""

    id: str
    version: str = "1"
    api_version: int = 1


def test_the_markdown_budget_shrinks_rows_until_the_text_fits() -> None:
    """Rows go 10, 5, 3, ... as needed; the note says tables were cut."""
    data = {"items": [{"name": f"item{i}", "ms": i} for i in range(40)]}
    report = _report(**{"acme.a": data})
    exporter = Exporter("acme.noop", lambda _: None)
    full, _ = _export(report, "markdown", exporter)
    assert full is not None
    note = normalize(TRUNCATED_NOTE)
    assert note not in normalize(full) and "item39" in full
    limit = len(full.encode()) - 1
    text, _ = export_report(
        report, "markdown", cast("tuple[Plugin, ...]", (exporter,)), limit_bytes=limit
    )
    assert text is not None and "item9" in text and "item10" not in text
    assert normalize(text).endswith(note)
    assert exporter.calls == [None, None, 10]


def test_the_budget_ends_at_zero_rows_when_nothing_fits() -> None:
    """The last attempt is taken whatever its size."""
    report = _report(**{"acme.a": {"items": [{"n": i} for i in range(20)]}})
    exporter = Exporter("acme.noop", lambda _: None)
    text, _ = export_report(
        report, "markdown", cast("tuple[Plugin, ...]", (exporter,)), limit_bytes=1
    )
    assert text is not None and "... 20 more" in normalize(text)
    assert exporter.calls[-1] == 0


def test_the_terminal_tree_shows_scalars_dicts_and_lists() -> None:
    """Keys with values, nested dicts indented, lists of scalars on one line, items with dashes."""
    data = {
        "name": "x",
        "ok": True,
        "none": None,
        "empty": {},
        "inner": {"a": 1.5},
        "tags": ["a", "b", 3],
        "rows": [{"k": 1, "v": {"w": 2}}, {"k": 2, "v": {"w": 3}}],
    }
    # The indentation is how the tree shows nesting, so it is compared exactly.
    assert tree_terminal("acme.a", data, None) == "\n".join(
        [
            "acme.a",
            "  name: x",
            "  ok: true",
            "  none: null",
            "  empty: {}",
            "  inner:",
            "    a: 1.5",
            "  tags: a, b, 3",
            "  rows:",
            "    - k: 1",
            "      v:",
            "        w: 2",
            "    - k: 2",
            "      v:",
            "        w: 3",
        ]
    )


def test_the_terminal_tree_caps_lists_at_rows() -> None:
    """Both kinds of list say how many entries they left out."""
    data = {"tags": ["a", "b", "c"], "rows": [{"k": 1}, {"k": 2}, {"k": 3}]}
    # The "... 1 more" line sits at the depth of the list it cuts.
    assert tree_terminal("acme.a", data, 2) == "\n".join(
        [
            "acme.a",
            "  tags: a, b ... 1 more",
            "  rows:",
            "    - k: 1",
            "    - k: 2",
            "    ... 1 more",
        ]
    )


def test_the_markdown_tree_is_a_details_block_of_bullets() -> None:
    """A collapsed block, so a long unknown section does not bury the known ones."""
    # Markdown needs the blank lines around a list in <details> and the indent of a nested bullet.
    assert tree_markdown("acme.a", {"n": 1, "rows": [{"k": 1}]}, None) == "\n".join(
        [
            "<details><summary>acme.a</summary>",
            "",
            "- n: 1",
            "- rows:",
            "  - k: 1",
            "",
            "</details>",
        ]
    )


@pytest.mark.parametrize("data", [3, "text", [], [[1, 2], [3]]])
def test_the_tree_takes_a_section_that_is_not_a_dict(data: object) -> None:
    """Any JSON value is a valid section, so the tree must not crash on one."""
    assert tree_terminal("acme.a", data, None).startswith("acme.a")


@dataclass
class _Perfetto(Exporter):
    """An exporter that declares the one format it draws."""

    formats: tuple[str, ...] = ("perfetto",)


def test_only_the_plugins_of_the_requested_format_run_and_report() -> None:
    """A plugin of another format is not called, and cannot fail this one; no formats means all.

    A plugin without the export hook gets no status at all.
    """
    report = _report(**{"acme.a": {"n": 1}})
    other = _Perfetto("acme.trace", lambda c: c.write("{}"))
    any_format = Exporter("acme.any", lambda _: None)
    selection = cast("tuple[Plugin, ...]", (_AnalyzerStub("acme.t"), any_format, other))
    text, statuses = export_report(report, "terminal", selection)
    assert text is not None
    assert [(s.id, s.status) for s in statuses] == [("acme.any", "ok")]
    assert other.calls == []
    text, statuses = export_report(report, "perfetto", selection)
    # A document is the exporter's text as written, so it is compared exactly.
    assert text == "{}"
    assert [(s.id, s.status) for s in statuses] == [("acme.any", "ok"), ("acme.trace", "ok")]
