"""``core.sizes`` counts what the build wrote, once each, by kind and by target."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from longpole.core.analysis import sizes as cs
from longpole.jsonfields import load_dataclass
from longpole.paths import RootedPath
from longpole.report import REPORT_FILE, Report, write_report
from longpole.run import Command, Output, Run
from tests.support.reports import EPOCH_MS, report_of, sample_run, session, validate_report
from tests.support.runs import build_file, command, run_of, target
from tests.support.schemas import report_errors


def _read(report: Report) -> cs.SizesData:
    section = report.sections["core.sizes"]
    assert section.version == cs.SECTION_VERSION
    return load_dataclass(cs.SizesData, section.data)


def _data(run: Run, *, top: int = 10) -> cs.SizesData:
    report = report_of(run, cs.PLUGIN, top=top)
    status = next(s for s in report.plugins if s.id == "core.sizes")
    assert status.status == "ok", status.message
    return _read(report)


def _sized(base: Command, *sizes: tuple[str, int]) -> Command:
    """The command writing these build paths with these sizes."""
    return replace(base, outputs=tuple(Output(path=build_file(p), size=n) for p, n in sizes))


def _build(*commands: Command, targets: tuple[str, ...] = ()) -> Run:
    run = run_of(*commands, targets=[target(f"{n}::@1", n) for n in targets])
    return replace(run, sessions=(session("build", 0, 100),))


def test_the_sample_is_classified_through_its_targets() -> None:
    """Objects come from compiles, generated files from customs, libraries from link targets."""
    data = _data(sample_run())
    assert data.total_bytes == 700
    assert [(k.kind, k.count, k.total_bytes) for k in data.by_kind] == [
        ("library", 3, 300),
        ("object", 3, 300),
        ("generated", 1, 100),
    ]
    assert [(t.target, t.count, t.total_bytes) for t in data.by_target] == [
        ("a", 2, 200),
        ("b", 2, 200),
        ("c", 2, 200),
    ], "a generator without a target is charged to none; ties go by name"
    assert len(data.largest) == 7


def test_a_link_takes_its_kind_from_the_target_type() -> None:
    """An executable target gives an executable; a shared library gives a library."""
    run = run_of(
        command("build:1", "link", target="tool", outputs=("tool",)),
        command("build:2", "link", target="z", outputs=("libz.so",)),
        targets=[
            target("tool::@1", "tool", type_="EXECUTABLE"),
            target("z::@1", "z", type_="SHARED_LIBRARY"),
        ],
    )
    data = _data(replace(run, sessions=(session("build", 0, 100),)))
    kinds = {a.path.path: a.kind for a in data.largest}
    assert kinds == {"tool": "executable", "libz.so": "library"}


def test_an_output_written_twice_counts_once_at_its_final_size() -> None:
    """The archive ar creates and ranlib rewrites is one artifact, not two."""
    run = _build(
        _sized(command("build:1", "link", target="y"), ("liby.a", 1000)),
        _sized(command("build:2", "link", start=5, target="y"), ("liby.a", 1040)),
        targets=("y",),
    )
    data = _data(run)
    assert data.total_bytes == 1040
    assert [a.path.path for a in data.largest] == ["liby.a"]
    assert data.by_target[0].count == 1


def test_without_a_target_the_extension_decides() -> None:
    """A link output with a library suffix is a library, anything else an executable.

    A link needs a target name to be an action, but no target graph has to know it.
    """
    run = _build(
        command("build:1", "link", target="z", outputs=("libz.so.1.2",)),
        command("build:2", "link", target="tool", outputs=("tool",)),
        command("build:3", "link", target="w", outputs=("w.dll",)),
    )
    kinds = {a.path.path: a.kind for a in _data(run).largest}
    assert kinds == {"libz.so.1.2": "library", "tool": "executable", "w.dll": "library"}


def test_custom_outputs_are_generated_files_charged_to_no_target() -> None:
    """A generator is its own kind and belongs to nothing."""
    run = _build(_sized(command("build:1", "custom"), ("gen.c", 77)))
    data = _data(run)
    assert [(k.kind, k.total_bytes) for k in data.by_kind] == [("generated", 77)]
    assert data.by_target == ()
    assert data.largest[0].target is None


def test_top_caps_the_tables_but_not_the_totals() -> None:
    """``--top`` limits the per-target and largest tables; kinds and the total stay whole."""
    data = _data(sample_run(), top=1)
    assert len(data.by_target) == 1
    assert len(data.largest) == 1
    assert data.total_bytes == 700
    assert sum(k.count for k in data.by_kind) == 7


def test_the_largest_come_first_and_ties_go_by_path() -> None:
    """Order is by size, then by path, so the same run gives the same report."""
    run = _build(
        _sized(command("build:1", "custom"), ("b.c", 5), ("a.c", 5), ("c.c", 9)),
    )
    assert [a.path for a in _data(run).largest] == [
        RootedPath(root="build", path="c.c"),
        RootedPath(root="build", path="a.c"),
        RootedPath(root="build", path="b.c"),
    ]


def test_a_run_without_outputs_is_empty() -> None:
    """No recorded output means zero and empty tables."""
    data = _data(_build(command("build:1", "custom", start=EPOCH_MS)))
    assert (data.total_bytes, data.by_kind, data.by_target, data.largest) == (0, (), (), ())


def test_the_section_validates_and_survives_a_round_trip(tmp_path: Path) -> None:
    """The written file obeys the published schema and reads back to the same data."""
    report = report_of(sample_run(), cs.PLUGIN)
    write_report(tmp_path / REPORT_FILE, report)
    validate_report(tmp_path / REPORT_FILE)
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    assert _read(report) == load_dataclass(cs.SizesData, document["sections"]["core.sizes"]["data"])


def test_an_unknown_kind_is_refused_by_the_schema(tmp_path: Path) -> None:
    """The kinds are a closed set in the schema."""
    report = report_of(sample_run(), cs.PLUGIN)
    write_report(tmp_path / REPORT_FILE, report)
    document = json.loads((tmp_path / REPORT_FILE).read_text("utf-8"))
    document["sections"]["core.sizes"]["data"]["by_kind"][0]["kind"] = "banana"
    assert report_errors(document) != []
