"""Hand-made runs for tests of the facts, the core and the plugins.

:func:`run_of` makes a run of hand-made commands, targets and tests;
:func:`sample_run` is a small chain build, for tests that need a whole pass.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import get_args

from longpole.model import BuildHeader, OperationKind, SystemInfo, Tree
from longpole.paths import PathRoots, RootedPath
from longpole.run import (
    Command,
    EdgeKind,
    Frame,
    Output,
    Run,
    Session,
    Source,
    Target,
    TargetEdge,
    TargetGraph,
    TestDefinition,
)
from longpole.store import operation_name

BUILD = RootedPath(root="build", path=".")


def build_file(path: str) -> RootedPath:
    """A path under the build tree."""
    return RootedPath(root="build", path=path)


def source_file(path: str) -> RootedPath:
    """A path under the source tree."""
    return RootedPath(root="source", path=path)


def command(
    id_: str,
    role: str,
    *,
    start: int = 0,
    duration: int = 10,
    session: OperationKind = "build",
    target: str | None = None,
    source: str | None = None,
    outputs: Sequence[str] = (),
    test_name: str | None = None,
    result: int | None = 0,
    language: str | None = None,
    config: str | None = None,
    trace: Path | None = None,
) -> Command:
    """One command; ``outputs`` are build paths of 100 bytes each, ``source`` a source path."""
    return Command(
        id=id_,
        session=session,
        role=role,
        command_line=None if role == "build" else f"cmd {id_}",
        working_dir=BUILD,
        result=result,
        stdout=None,
        stderr=None,
        start_ms=start,
        duration_ms=duration,
        outputs=tuple(Output(path=build_file(path), size=100) for path in outputs),
        target=target,
        source=None if source is None else source_file(source),
        language=language,
        config=config,
        test_name=test_name,
        metrics=None,
        host_load=None,
        extra={},
        trace=trace,
    )


def target(
    fileapi_id: str,
    name: str,
    *,
    type_: str = "STATIC_LIBRARY",
    imported: bool = False,
    artifacts: Sequence[str] = (),
    generated: Sequence[str] = (),
) -> Target:
    """A target; ``generated`` are build-relative sources the build produces."""
    return Target(
        id=fileapi_id,
        name=name,
        type=type_,
        imported=imported,
        labels=(),
        defined_at=(),
        artifacts=tuple(build_file(path) for path in artifacts),
        sources=tuple(
            Source(path=build_file(path), generated=True, language="C") for path in generated
        ),
    )


def target_edge(
    kind: EdgeKind,
    dependent: str,
    dependency: str,
    *,
    line: int | None = None,
    command: str | None = None,
) -> TargetEdge:
    """``line`` gives the edge a backtrace frame in ``CMakeLists.txt``."""
    frames = (
        ()
        if line is None
        else (Frame(file=source_file("CMakeLists.txt"), line=line, command=command),)
    )
    return TargetEdge(
        kind=kind, target=dependent, dependency=dependency, fragment=None, backtrace=frames
    )


def listed_test(
    name: str, program: str | None = None, *, line: int | None = None
) -> TestDefinition:
    """A test of the listing; ``program`` is a build-relative path, ``line`` its ``add_test``."""
    return TestDefinition(
        name=name,
        config=None,
        argv=None,
        program=None if program is None else build_file(program),
        working_dir=None,
        defined_at=()
        if line is None
        else (Frame(file=source_file("CMakeLists.txt"), line=line, command="add_test"),),
        properties={},
    )


HEADER = BuildHeader(
    build="2026-12-17_10-15-00.123",
    key="2026-12-17_10-14-00.0000_a1b2c3",
    tree=Tree(build_dir="/b", source_dir="/s", cmake_version="4.4.4", generator="Ninja"),
)


def run_of(
    *commands: Command,
    targets: Sequence[Target] = (),
    edges: Sequence[TargetEdge] = (),
    tests: Sequence[TestDefinition] = (),
) -> Run:
    """A run with :data:`HEADER`, and a session over the commands of each kind they name."""
    sessions: list[Session] = []
    for kind in get_args(OperationKind):
        spanned = [c for c in commands if c.session == kind]
        if spanned:
            start = min(c.start_ms for c in spanned)
            end = max(c.start_ms + c.duration_ms for c in spanned)
            sessions.append(
                Session(
                    kind=kind,
                    operation=f"{HEADER.key}/{kind}",
                    start_ms=start,
                    duration_ms=end - start,
                    host=None,
                    warnings=(),
                    labels=(),
                )
            )
    return Run(
        header=HEADER,
        roots=PathRoots(source=("/s",), build=("/b",)),
        sessions=tuple(sessions),
        targets=TargetGraph(nodes=tuple(targets), edges=tuple(edges)),
        commands=commands,
        tests=tuple(tests),
        warnings=(),
    )


EPOCH_MS = 1_700_000_000_000


def _session(kind: OperationKind, start: int, duration: int) -> Session:
    """A session of one kind, starting ``start`` ms after the epoch of the samples."""
    name = "" if kind == "configure" else f"/{operation_name(EPOCH_MS + start)}"
    return Session(
        kind=kind,
        operation=f"{HEADER.key}/{kind}{name}",
        start_ms=EPOCH_MS + start,
        duration_ms=duration,
        host=SystemInfo(
            os_name=None,
            os_version=None,
            hostname=None,
            processor_name=None,
            logical_cpus=8,
            physical_cpus=None,
            total_memory_mib=None,
        ),
        warnings=(),
        labels=(),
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

    Targets ``a``, ``b`` and ``c`` form a chain of links, each with a compile
    of its generated source and a link of ``lib<name>.dylib``. The configure,
    build and test sessions each have their command and their wrapper times.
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
            _session("configure", 0, 272),
            _session("build", 900, 1506),
            _session("test", 3000, 60),
        ),
    )
