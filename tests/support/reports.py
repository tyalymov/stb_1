"""A hand-made run, taken through enrich and analyze, for tests of analyzers and renderers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from longpole.analyze import analyze_run
from longpole.enrich import enrich_run
from longpole.enriched import Enriched
from longpole.model import BuildHeader, DataVersion, Environment, Tree
from longpole.plugins import (
    core_actions,
    core_custom,
    core_files,
    core_link_inputs,
    core_schedule,
    core_tests,
    engine,
)
from longpole.plugins.api import Plugin
from longpole.report import Report
from longpole.run import Command, Host, Run, RunHeader, Session, SessionKind, TargetEdge
from tests.support.runs import (
    CMakeStandIn,
    command,
    listed_test,
    run_of,
    target,
    target_edge,
)
from tests.support.schemas import report_errors

EPOCH_MS = 1_700_000_000_000

ENRICHERS: tuple[Plugin, ...] = (
    CMakeStandIn(),
    core_actions.PLUGIN,
    core_files.PLUGIN,
    core_custom.PLUGIN,
    core_link_inputs.PLUGIN,
    core_schedule.PLUGIN,
    core_tests.PLUGIN,
)
"""The built-in enrich plugins, with a stand-in for ``core.cmake``, which only assembles."""


def session(kind: SessionKind, start: int, duration: int, *, capture: str | None = None) -> Session:
    """A session of one kind, starting ``start`` ms after the epoch of the samples."""
    return Session(
        kind=kind,
        capture=capture or f"20261217T10{start // 1000:02d}00.000Z-{kind[:3]}000",
        hook="postCMakeBuild",
        data_version=DataVersion(major=1, minor=1),
        start_ms=EPOCH_MS + start,
        duration_ms=duration,
        environment=Environment(cmake_version="4.4.4", generator="Ninja"),
        host=Host(
            os_name=None,
            os_version=None,
            hostname=None,
            processor_name=None,
            logical_cpus=8,
            physical_cpus=None,
            total_memory_mib=None,
            extra={},
        ),
    )


def _chain_edges() -> list[TargetEdge]:
    """``b`` and ``c`` link what is before them (``CMakeLists.txt`` 40-42) and are ordered so."""
    pairs = (("b", "a", 40), ("c", "b", 41), ("c", "a", 42))
    edges: list[TargetEdge] = []
    for dependent, dependency, line in pairs:
        ids = (f"{dependent}::@1", f"{dependency}::@1")
        edges.append(target_edge("links", *ids, line=line, command="target_link_libraries"))
        edges.append(target_edge("depends", *ids))
    return edges


def sample_run() -> Run:
    """A small chain build: configure, a custom command, three compiles and links, one test.

    Targets ``a``, ``b`` and ``c`` form a chain of links. Every compile takes 24 ms
    and every link 36 ms, so the build session's leaf work is 30 + 72 + 108 ms and
    its span, set by the ``build`` wrapper, is 1506 ms. The test session has a
    ``ctest`` wrapper around one 50 ms test.
    """
    built = [
        command(
            "build:1",
            "custom",
            session="build",
            start=EPOCH_MS + 910,
            duration=30,
            outputs=("gen_a.c",),
        )
    ]
    for offset, name in enumerate(("a", "b", "c")):
        start = EPOCH_MS + 1000 + offset * 400
        built.append(
            command(
                f"build:{2 + 2 * offset}",
                "compile",
                session="build",
                start=start,
                duration=24,
                target=name,
                source=f"gen_{name}.c",
                outputs=(f"CMakeFiles/{name}.dir/gen_{name}.c.o",),
                language="C",
            )
        )
        built.append(
            command(
                f"build:{3 + 2 * offset}",
                "link",
                session="build",
                start=start + 30,
                duration=36,
                target=name,
                outputs=(f"lib{name}.dylib",),
                language="C",
            )
        )
    commands = (
        command("configure:1", "configure", session="configure", start=EPOCH_MS, duration=272),
        command("build:0", "build", session="build", start=EPOCH_MS + 900, duration=1506),
        *built,
        command("test:1", "ctest", session="test", start=EPOCH_MS + 3000, duration=60),
        command(
            "test:2",
            "test",
            session="test",
            start=EPOCH_MS + 3005,
            duration=50,
            test_name="t1",
        ),
    )
    run = run_of(
        *commands,
        targets=[target(f"{n}::@1", n, artifacts=(f"lib{n}.dylib",)) for n in ("a", "b", "c")],
        edges=_chain_edges(),
        tests=[listed_test("t1", line=12)],
    )
    return replace(
        run,
        sessions=(
            session("configure", 0, 272),
            session("build", 900, 1506),
            session("test", 3000, 60),
        ),
    )


def without_session(run: Run, kind: SessionKind) -> Run:
    """The run as if the session of this kind had not been captured."""
    return replace(
        run,
        sessions=tuple(s for s in run.sessions if s.kind != kind),
        commands=tuple(c for c in run.commands if c.session != kind),
    )


def failing(run: Run, command_id: str, result: int) -> Run:
    """The run with one command exiting with another status."""
    swap: Sequence[Command] = tuple(
        replace(c, result=result) if c.id == command_id else c for c in run.commands
    )
    return replace(run, commands=tuple(swap))


def enriched_of(run: Run) -> Enriched:
    """Enrich in memory with the built-in plugins; every one must end ``ok``."""
    enriched = enrich_run(run, engine.order(ENRICHERS), store_root=Path("/nowhere"))
    assert [s.status for s in enriched.plugins if s.status != "ok"] == []
    return enriched


def header_of(header: RunHeader) -> BuildHeader:
    """The report header of a hand-made run: its roots, labels and build tree."""
    return BuildHeader(
        build="2026-12-17_10-15-00.123",
        key="2026-12-17_10-14-00.0000_a1b2c3",
        tree=None
        if header.build_dir is None
        else Tree(build_dir=header.build_dir, cmake_version="4.4.4", generator="Ninja"),
        source_dir=header.source_dir,
        source_root=header.source_root,
        labels=header.labels,
        tool_version=header.tool_version,
    )


def analyzed(run: Run, *analyzers: Plugin, top: int = 10) -> Report:
    """Enrich the run and run the analyzers over it."""
    plugins = engine.order([*ENRICHERS, *analyzers])
    return analyze_run(enriched_of(run), plugins, top=top, header=header_of(run.run))


def validate_report(path: Path) -> None:
    """Assert that a ``report.json`` obeys the published schema."""
    document = json.loads(path.read_text("utf-8"))
    assert report_errors(document) == []
