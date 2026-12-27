"""What the ``clang`` plugin writes into the report: header files, discovered reads, ext."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from longpole.paths import PathRoots, RootedPath
from longpole.plugins import registry
from longpole.plugins.api import EnrichContext, Reason
from longpole.plugins.clang import NO_TRACES_HINT
from tests.support.clang import (
    LIGHT,
    Reported,
    pair,
    total,
    trace,
    traced,
    two_traces,
    with_clang,
)
from tests.support.plugins import Probe
from tests.support.runs import command, run_of, target
from tests.support.text import normalize

A_CPP = "compile:app:source:a.cpp"
B_CPP = "compile:app:source:b.cpp"


def _authors(report: Reported, type_: str) -> dict[str, str | None]:
    """The key of each node of one type, and the plugin that made it."""
    found = report.rows(
        "SELECT n.key, p.name FROM nodes n LEFT JOIN plugins p ON p.id = n.plugin_id"
        " WHERE n.type = ?",
        type_,
    )
    return {str(key): None if name is None else str(name) for key, name in found}


def test_two_traced_compiles_read_one_file_node_per_header(tmp_path: Path) -> None:
    """Each compile gets ext and a discovered read per header; a header seen twice is one node."""
    report = traced(tmp_path, two_traces())
    assert report.clang_status == "ok"
    headers = [key for key, plugin in _authors(report, "file").items() if plugin == "clang"]
    assert sorted(headers) == [
        "file:external:/sdk/usr/include/vector",
        "file:source:include/heavy.hpp",
        "file:source:include/light.hpp",
    ]
    reads = report.discovered()
    assert len(reads) == 4
    heavy = reads["file:source:include/heavy.hpp", A_CPP]
    assert (heavy.plugin, heavy.origin, heavy.facts) == ("clang", "measured", ("command:build:1",))
    assert heavy.ext == {"us": 3000, "self_us": 3000, "count": 1}
    assert "build:1 included include/heavy.hpp (-ftime-trace)" in normalize(heavy.reason)
    assert ("file:source:include/heavy.hpp", B_CPP) in reads
    assert report.ext(B_CPP) == {
        "compiler_us": 2500,
        "frontend_us": None,
        "backend_us": None,
        "headers_us": None,
        "headers": 1,
        "phases": [],
    }


def test_a_header_the_build_wrote_is_read_through_the_core_node(tmp_path: Path) -> None:
    """A custom command wrote gen.h: the compile reads that node, which stays the core's."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair("/b/gen.h", 0, 10)), encoding="utf-8")
    report = with_clang(
        tmp_path,
        run_of(
            command("build:1", "custom", outputs=("gen.h",)),
            command("build:2", "compile", start=10, target="app", source="a.cpp", trace=file),
        ),
    )
    assert report.clang_status == "ok"
    assert list(report.discovered()) == [("file:build:gen.h", A_CPP)]
    assert _authors(report, "file")["file:build:gen.h"] is None


def test_a_header_read_an_earlier_plugin_added_keeps_that_edge(tmp_path: Path) -> None:
    """The report takes one reads edge per pair, so clang skips the pair and stays ok.

    ``acme.headers`` comes before ``clang`` by id, though it is given after it.
    """
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair(LIGHT, 0, 10)), encoding="utf-8")

    def add_read(ctx: EnrichContext) -> None:
        [(compile_,)] = ctx.rows("SELECT id FROM nodes WHERE key = ?", A_CPP)
        ctx.add_edge(
            "reads",
            ctx.file(RootedPath(root="source", path="include/light.hpp")),
            int(str(compile_)),
            origin="matched",
            kind="discovered",
            reason=Reason(text="a.cpp includes light.hpp", facts=("command:build:1",)),
        )

    run = run_of(command("build:1", "compile", target="app", source="a.cpp", trace=file))
    report = with_clang(tmp_path, run, Probe("acme.headers", add_read))
    assert report.rows("SELECT name FROM plugins ORDER BY id") == [("acme.headers",), ("clang",)]
    assert report.clang_status == "ok"
    (read,) = report.discovered().values()
    assert (read.plugin, read.ext) == ("acme.headers", None)
    assert report.ext(A_CPP)["headers"] == 1


def test_the_compiles_own_source_in_the_trace_gets_no_discovered_read(tmp_path: Path) -> None:
    """The core already has the source read as explicit, so the header list leaves it out."""
    text = trace(*pair("/s/a.cpp", 0, 10), *pair(LIGHT, 20, 30))
    report = traced(tmp_path, {1: text})
    assert report.clang_status == "ok"
    assert list(report.discovered()) == [("file:source:include/light.hpp", A_CPP)]
    reads = report.rows(
        "SELECT r.kind FROM edges e JOIN edge_reads r ON r.edge_id = e.id"
        " JOIN nodes n ON n.id = e.source_id WHERE n.key = 'file:source:a.cpp'"
    )
    assert reads == [("explicit",)]
    assert report.ext(A_CPP)["headers"] == 1


def test_a_relative_header_path_is_joined_to_the_compile_directory(tmp_path: Path) -> None:
    """The working directory of the compile is the build tree, so the path is read from there."""
    report = traced(tmp_path, {1: trace(*pair("../inc/x.h", 0, 10))})
    assert ("file:external:/inc/x.h", A_CPP) in report.discovered()


@pytest.mark.parametrize(
    ("first", "second", "header", "path"),
    [
        ("/s/include/x.h", "../s/include/x.h", "file:source:include/x.h", "include/x.h"),
        ("/b/sub/../gen.h", "gen.h", "file:build:gen.h", "gen.h"),
    ],
    ids=["absolute-and-relative", "dotdot-and-relative"],
)
def test_two_spellings_of_one_header_are_one_read_with_the_times_added(
    tmp_path: Path, first: str, second: str, header: str, path: str
) -> None:
    """The first spelling includes light.hpp, so its ``us`` and ``self_us`` differ.

    The reason names the header once, by the path the report roots it at.
    """
    text = trace(*pair(first, 0, 3000), *pair(LIGHT, 1000, 2000), *pair(second, 5000, 6500))
    report = traced(tmp_path, {1: text})
    reads = [read for (source, _), read in report.discovered().items() if source == header]
    assert len(reads) == 1
    (read,) = reads
    assert read.ext == {"us": 4500, "self_us": 3500, "count": 2}
    assert f"build:1 included {path} (-ftime-trace)" in normalize(read.reason)


def test_a_header_that_includes_itself_by_another_spelling_is_counted_once(tmp_path: Path) -> None:
    text = trace(*pair("../s/include/x.h", 20, 60), *pair("/s/include/x.h", 0, 100))
    read = traced(tmp_path, {1: text}).discovered()[("file:source:include/x.h", A_CPP)]
    assert read.ext == {"us": 100, "self_us": 100, "count": 2}


def test_a_relative_header_without_a_compile_directory_is_skipped(tmp_path: Path) -> None:
    """With no build root in the run, a relative path has nothing to be joined to."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair("x.h", 0, 10), *pair(LIGHT, 20, 30)), encoding="utf-8")
    run = run_of(command("build:1", "compile", target="app", source="a.cpp", trace=file))
    report = with_clang(tmp_path, replace(run, roots=PathRoots(source=("/s",), build=())))
    assert report.clang_status == "ok"
    (warning,) = report.clang_warnings
    assert "build:1: header x.h skipped" in normalize(warning)
    assert list(report.discovered()) == [("file:source:include/light.hpp", A_CPP)]


@pytest.mark.parametrize(
    ("text", "warning"),
    [
        (None, "trace of build:1 skipped"),
        ("{not json", "trace of build:1 skipped"),
        ("[]", "no traceEvents"),
    ],
    ids=["missing-file", "bad-json", "other-format"],
)
def test_an_unusable_trace_is_a_warning_and_the_plugin_stays_ok(
    tmp_path: Path, text: str | None, warning: str
) -> None:
    """A pruned file, bad JSON and another compiler's format are skipped."""
    report = traced(tmp_path, {1: text})
    assert report.clang_status == "ok"
    assert any(warning in normalize(w) for w in report.clang_warnings)
    assert report.discovered() == {}


def test_a_trace_of_a_command_without_a_compile_action_is_skipped(tmp_path: Path) -> None:
    """A link command with a trace file makes no compile action, so its trace is not read."""
    file = tmp_path / "trace.json"
    file.write_text(two_traces()[1], encoding="utf-8")
    report = with_clang(tmp_path, run_of(command("build:1", "link", target="app", trace=file)))
    assert report.clang_status == "ok"
    skipped, hint = report.clang_warnings
    assert "trace of build:1 belongs to no compile action" in normalize(skipped)
    assert hint == NO_TRACES_HINT
    assert report.discovered() == {}


def test_a_second_trace_for_one_action_is_skipped(tmp_path: Path) -> None:
    """Two compiles of ``a.cpp`` make one action: the first trace stays, the second warns."""
    traces = two_traces()
    files = [tmp_path / "trace1.json", tmp_path / "trace2.json"]
    for file, text in zip(files, (traces[1], traces[2]), strict=True):
        file.write_text(text, encoding="utf-8")
    compiles = (
        command(f"build:{n}", "compile", start=n, target="app", source="a.cpp", trace=file)
        for n, file in enumerate(files, start=1)
    )
    report = with_clang(tmp_path, run_of(*compiles))
    (warning,) = report.clang_warnings
    warning = normalize(warning)
    assert f"{A_CPP} has more than one trace" in warning and "build:2" in warning
    assert report.ext(A_CPP)["compiler_us"] == 5000


def test_a_compile_waits_for_the_writer_of_a_header_its_trace_names(tmp_path: Path) -> None:
    """The core alone orders the pair by the target; clang's discovered read makes it data."""
    file = tmp_path / "trace.json"
    file.write_text(trace(*pair("/b/gen.h", 0, 10)), encoding="utf-8")
    run = run_of(
        command("build:1", "custom", start=0, outputs=("gen.h",)),
        command("build:2", "compile", start=20, target="a", source="a.c", trace=file),
        targets=[target("a::@1", "a", generated=("gen.h",))],
    )
    report = with_clang(tmp_path, run)
    found = report.rows(
        "SELECT w.cause, e.reason_text FROM edges e JOIN edge_waits w ON w.edge_id = e.id"
        " JOIN nodes waiter ON waiter.id = e.source_id JOIN nodes waited ON waited.id = e.target_id"
        " WHERE waiter.key = 'compile:a::@1:source:a.c' AND waited.key = 'custom:build:gen.h'"
    )
    ((cause, reason),) = found
    assert cause == "data"
    assert "reads gen.h, written by custom command gen.h" in normalize(str(reason))


def test_clang_is_found_through_the_package_entry_point() -> None:
    """The package registers it like any other installed plugin."""
    entries = registry.available()["clang"]
    assert [ep.value for ep in entries] == ["longpole.plugins.clang:PLUGIN"]


def test_selecting_no_plugin_does_not_import_the_plugin() -> None:
    """No selected plugin leaves ``longpole.plugins.clang`` out of ``sys.modules``."""
    code = (
        "import sys; from longpole.plugins import registry; registry.select(()); "
        "sys.exit(1 if 'longpole.plugins.clang' in sys.modules else 0)"
    )
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0


def test_all_phases_of_a_compile_are_stored(tmp_path: Path) -> None:
    """The action keeps every phase of the trace, however many there are."""
    text = trace(*(total(f"P{n:02d}", n + 1) for n in range(30)))
    report = traced(tmp_path, {1: text})
    assert len(report.ext(A_CPP)["phases"]) == 30


@pytest.mark.parametrize(
    ("text", "warnings", "extended"),
    [
        (
            '{"traceEvents": [{"name": "Total X", "ph": "X", "dur": 1e999, "args": {"count": 1}}]}',
            [],
            [(A_CPP,), (B_CPP,)],
        ),
        (
            '{"traceEvents": [{"name": "Source", "ph": "X", "ts": Infinity, "dur": 1}]}',
            [],
            [(A_CPP,), (B_CPP,)],
        ),
        ("[" * 100_000 + "]" * 100_000, ["trace of build:1 skipped"], [(B_CPP,)]),
    ],
    ids=["huge-total", "infinite-ts", "deep-nesting"],
)
def test_an_odd_event_is_skipped_and_an_unreadable_trace_warns(
    tmp_path: Path, text: str, warnings: list[str], extended: list[tuple[str]]
) -> None:
    report = traced(tmp_path, {1: text, 2: two_traces()[2]})
    assert report.clang_status == "ok"
    assert [normalize(w).split(": ")[0] for w in report.clang_warnings] == warnings
    found = report.rows("SELECT n.key FROM ext x JOIN nodes n ON n.id = x.node_id ORDER BY n.key")
    assert found == extended
    assert ("file:source:include/heavy.hpp", B_CPP) in report.discovered()


def test_a_list_or_object_in_the_track_of_an_event_skips_only_that_event(tmp_path: Path) -> None:
    fields: tuple[tuple[str, object], ...] = (("pid", []), ("tid", {}), ("cat", []), ("id", {}))
    bad: list[dict[str, object]] = [
        {**event, field: value} for field, value in fields for event in pair("bad.h", 20, 30)
    ]
    bad.append(
        {"name": "Source", "ph": "X", "pid": [], "ts": 40, "dur": 5, "args": {"detail": "x.h"}}
    )
    report = traced(tmp_path, {1: trace(*bad, *pair(LIGHT, 0, 10)), 2: two_traces()[2]})
    assert (report.clang_status, report.clang_warnings) == ("ok", ())
    assert set(report.discovered()) == {
        ("file:source:include/light.hpp", A_CPP),
        ("file:source:include/heavy.hpp", B_CPP),
    }


def test_header_keys_do_not_depend_on_a_symlink_that_is_gone(tmp_path: Path) -> None:
    """The source dir was configured as ``link``, which is resolved to ``real`` in the run.

    The trace spells headers through ``link``. The link does not exist at
    report, and the keys are still ``source:``, from the spellings the run's roots kept.
    """
    link, real = tmp_path / "link", tmp_path / "real"
    spelled = trace(*pair(f"{link}/include/x.hpp", 0, 10))
    roots = PathRoots(source=(str(link), str(real)), build=("/b",))
    report = traced(tmp_path, {1: spelled}, roots=roots)
    assert {header for header, _ in report.discovered()} == {"file:source:include/x.hpp"}


def test_the_plugin_never_asks_the_file_system_about_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header outside both trees is external, as written and normalized, without realpath.

    Writing the report resolves paths of its own, so only a header path is refused.
    """
    import os

    resolve = os.path.realpath

    def refuse(path: str, *args: object, **kwargs: object) -> str:
        if str(path).startswith(("/sdk", "/s/")):
            raise AssertionError(f"realpath({path!r}) at report")
        return resolve(path, *args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(os.path, "realpath", refuse)
    text = trace(*pair("/sdk/x/../y.h", 0, 10), *pair("/s/include/z.h", 0, 10))
    report = traced(tmp_path, {1: text})
    headers = {header for header, _ in report.discovered()}
    assert headers == {"file:external:/sdk/y.h", "file:source:include/z.h"}
