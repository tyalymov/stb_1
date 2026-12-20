"""Stores filled the way the callback fills them, from CMake-shaped files the test writes.

The store keeps what CMake wrote and parses it when read, so a test that wants
known numbers in a store writes an index, its snippets, the content file and a
File API reply into a build tree of its own, and lets the real
:func:`longpole.capture.record` store them. :func:`sample_pass` does that for a
configure, a build, a test run and an install of a small chain project.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from longpole.capture import Recording, record
from longpole.cmake import fileapi
from longpole.jsonfields import Json
from longpole.model import DataVersion, HostLoad, ProcessMetrics
from longpole.store import Store

CONTENT = "content/cmake-2026-12-01T00-00-00-0000.json"
"""The content file of the sample configure; its key time is 2026-12-01 00:00:00 UTC."""

START_MS = 1_796_083_201_000
"""When the sample pass starts by default: one second after :data:`CONTENT` was written."""

HOOKS = {
    "configure": "postGenerate",
    "build": "postCMakeBuild",
    "test": "postCTest",
    "install": "postCMakeInstall",
}
"""The hook that delivers each kind of operation in a sample pass."""

SYSTEM: dict[str, object] = {
    "OSName": "macOS",
    "OSVersion": "25.6.0",
    "hostname": "box",
    "processorName": "Apple M3",
    "numberOfLogicalCPU": 12,
    "numberOfPhysicalCPU": 12,
    "totalPhysicalMemory": 36864,
}
"""The ``staticSystemInformation`` of every sample index."""


@dataclass(frozen=True, kw_only=True)
class StepSpec:
    """One snippet to write: the fields the writer uses, named as the snippet spells them.

    ``cmake_content`` names :data:`CONTENT` unless told otherwise; CMake writes none for a
    ``test`` snippet, so a test step passes ``None``.
    """

    role: str
    command: str | None
    working_dir: str
    result: int | None
    time_start_ms: int
    duration_ms: int
    target: str | None = None
    target_labels: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    output_sizes: tuple[int, ...] = ()
    source: str | None = None
    language: str | None = None
    config: str | None = None
    test_name: str | None = None
    show_only: bool | None = None
    cmake_content: str | None = CONTENT
    trace_file: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    interrupt_signal: int | None = None
    process_metrics: ProcessMetrics | None = None
    host_load: HostLoad | None = None
    extra: dict[str, object] = field(default_factory=dict[str, object])


@dataclass(frozen=True, kw_only=True)
class TargetSpec:
    """One target of the File API reply to write."""

    id: str
    name: str
    type: str
    artifacts: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ToolchainSpec:
    """One toolchain of the File API reply to write."""

    language: str
    compiler_id: str | None
    compiler_path: str | None
    compiler_version: str | None


@dataclass(frozen=True, kw_only=True)
class IndexSpec:
    """One index to hand to the callback.

    Attributes:
        hook: The hook that fired.
        steps: One snippet each, in index order.
        data_version: Version the index and snippets claim.
        system: The index's ``staticSystemInformation``, or ``None``.
        trace: The index's ``trace`` file name, written empty, or ``None``.
        targets: Targets of the File API reply to write first, or ``None`` for none.
        edges: ``(dependent_id, dependency_id)`` pairs over the target ids.
        toolchains: Compilers of the reply.
    """

    hook: str
    steps: tuple[StepSpec, ...]
    data_version: DataVersion = field(default_factory=lambda: DataVersion(major=1, minor=2))
    system: dict[str, object] | None = field(default_factory=lambda: dict(SYSTEM))
    trace: str | None = None
    targets: tuple[TargetSpec, ...] | None = None
    edges: tuple[tuple[str, str], ...] = ()
    toolchains: tuple[ToolchainSpec, ...] = ()


def fake_tree(build_dir: Path, *, generator: str = "Ninja", cmake_version: str = "4.5.0") -> Path:
    """Make ``build_dir`` look configured: a ``CMakeCache.txt`` that names no ``ctest``.

    Returns the build tree with symlinks resolved, the spelling the store keeps.
    """
    build_dir.mkdir(parents=True, exist_ok=True)
    major, minor, patch = cmake_version.split(".")
    (build_dir / "CMakeCache.txt").write_text(
        f"CMAKE_GENERATOR:INTERNAL={generator}\n"
        f"CMAKE_CACHE_MAJOR_VERSION:INTERNAL={major}\n"
        f"CMAKE_CACHE_MINOR_VERSION:INTERNAL={minor}\n"
        f"CMAKE_CACHE_PATCH_VERSION:INTERNAL={patch}\n",
        encoding="utf-8",
    )
    return build_dir.resolve()


def record_index(
    store: Store, build_dir: Path, spec: IndexSpec, *, labels: tuple[str, ...] = ()
) -> Recording:
    """Write an index and its files into ``build_dir`` as CMake would, and record it.

    The snippets, the content files they name and the trace go into the tree's data
    directory, the reply into its File API reply directory. Like CMake, the index and
    its snippets are deleted once the callback returns; content files stay.
    """
    data = build_dir / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True, exist_ok=True)
    version = spec.data_version
    names: list[str] = []
    for position, step in enumerate(spec.steps):
        name = f"{step.role}-{position:03d}.json"
        (data / name).write_text(json.dumps(_snippet(step, version)), encoding="utf-8")
        names.append(name)
        content = data / step.cmake_content if step.cmake_content is not None else None
        if content is not None and not content.exists():
            content.parent.mkdir(parents=True, exist_ok=True)
            content.write_text("{}", encoding="utf-8")
    index: Json = {
        "version": {"major": version.major, "minor": version.minor},
        "buildDir": str(build_dir),
        "dataDir": str(data),
        "hook": spec.hook,
        "snippets": names,
    }
    if spec.system is not None:
        index["staticSystemInformation"] = dict(spec.system)
    if spec.trace is not None:
        (data / spec.trace).parent.mkdir(parents=True, exist_ok=True)
        (data / spec.trace).write_text("{}", encoding="utf-8")
        index["trace"] = spec.trace
    if spec.targets is not None:
        _write_reply(fileapi.reply_dir(build_dir), spec, str(build_dir))
    index_path = data / "index.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    try:
        return record(index_path, store, labels=labels)
    finally:
        for name in (*names, index_path.name):
            (data / name).unlink(missing_ok=True)


def _snippet(step: StepSpec, version: DataVersion) -> Json:
    """One snippet as CMake writes it, the inverse of ``snippets.command_from_snippet``."""
    document: Json = {
        "version": {"major": version.major, "minor": version.minor},
        "role": step.role,
        "workingDir": step.working_dir,
        "result": step.result,
        "timeStart": step.time_start_ms,
        "duration": step.duration_ms,
    }
    optional: dict[str, object] = {
        "command": step.command,
        "target": step.target,
        "source": step.source,
        "language": step.language,
        "config": step.config,
        "testName": step.test_name,
        "showOnly": step.show_only,
        "cmakeContent": step.cmake_content,
        "traceFile": step.trace_file,
        "stdout": step.stdout,
        "stderr": step.stderr,
        "interruptSignal": step.interrupt_signal,
    }
    document.update({key: value for key, value in optional.items() if value is not None})
    if step.target_labels:
        document["targetLabels"] = list(step.target_labels)
    if step.outputs:
        document["outputs"] = list(step.outputs)
    if step.output_sizes:
        document["outputSizes"] = list(step.output_sizes)
    if step.process_metrics is not None:
        document["processMetrics"] = {
            "maxRSS": step.process_metrics.max_rss_kib,
            "userTime": step.process_metrics.user_time_us,
            "systemTime": step.process_metrics.system_time_us,
        }
    if step.host_load is not None:
        document["dynamicSystemInformation"] = {
            "beforeHostMemoryUsed": step.host_load.memory_used_before_kib,
            "afterHostMemoryUsed": step.host_load.memory_used_after_kib,
            "beforeCPULoadAverage": step.host_load.load_average_before,
            "afterCPULoadAverage": step.host_load.load_average_after,
        }
    document.update(step.extra)
    return document


def _write_reply(reply_dir: Path, spec: IndexSpec, build_dir: str) -> None:
    """A File API reply directory answering our client with the given graph."""
    reply_dir.mkdir(parents=True, exist_ok=True)
    entries: list[Json] = []
    for position, target in enumerate(spec.targets or ()):
        name = f"target-{position}.json"
        entries.append({"id": target.id, "name": target.name, "jsonFile": name})
        (reply_dir / name).write_text(
            json.dumps(
                {
                    "id": target.id,
                    "name": target.name,
                    "type": target.type,
                    "artifacts": [{"path": path} for path in target.artifacts],
                    "sources": [{"path": path} for path in target.sources],
                    "dependencies": [
                        {"id": dependency}
                        for dependent, dependency in spec.edges
                        if dependent == target.id
                    ],
                }
            ),
            encoding="utf-8",
        )
    codemodel: Json = {
        "kind": "codemodel",
        # The source tree is the build tree's parent, as in the sample steps.
        "paths": {"source": str(Path(build_dir).parent), "build": build_dir},
        "configurations": [{"name": "", "targets": entries}],
    }
    listed: list[Json] = []
    for toolchain in spec.toolchains:
        compiler = {
            "id": toolchain.compiler_id,
            "path": toolchain.compiler_path,
            "version": toolchain.compiler_version,
        }
        listed.append(
            {
                "language": toolchain.language,
                "compiler": {key: value for key, value in compiler.items() if value is not None},
            }
        )
    index: Json = {
        "reply": {
            fileapi.CLIENT: {
                "query.json": {
                    "responses": [
                        {"kind": "codemodel", "jsonFile": "codemodel-v2.json"},
                        {"kind": "toolchains", "jsonFile": "toolchains-v1.json"},
                    ]
                }
            }
        }
    }
    for name, document in [
        ("codemodel-v2.json", codemodel),
        ("toolchains-v1.json", {"kind": "toolchains", "toolchains": listed}),
        ("index-2026-10-31T00-00-00-0000.json", index),
    ]:
        (reply_dir / name).write_text(json.dumps(document), encoding="utf-8")


SAMPLE_TARGETS = (
    TargetSpec(id="a::@1", name="a", type="SHARED_LIBRARY", artifacts=("liba.dylib",)),
    TargetSpec(id="b::@1", name="b", type="SHARED_LIBRARY", artifacts=("libb.dylib",)),
    TargetSpec(id="c::@1", name="c", type="EXECUTABLE", artifacts=("c",)),
)
"""The targets of the sample configure's reply: ``c`` links ``b`` links ``a``."""

SAMPLE_EDGES = (("b::@1", "a::@1"), ("c::@1", "b::@1"), ("c::@1", "a::@1"))


def sample_steps(
    kind: str, build_dir: Path, *, start_ms: int = START_MS, content: str = CONTENT
) -> tuple[StepSpec, ...]:
    """The snippets of one operation of a small chain project, starting at ``start_ms``.

    A configure is a ``configure`` and a ``generate``; a build is a ``cmakeBuild`` holding
    three compiles and three links; a test run is a ``ctest`` holding two tests; an install
    is one ``cmakeInstall``. Every optional field of a command is set somewhere in the build.
    The source tree is ``build_dir``'s parent.
    """
    build = str(build_dir)
    source = str(build_dir.parent)
    load = HostLoad(
        memory_used_before_kib=27907856.0,
        memory_used_after_kib=27908112.0,
        load_average_before=3.5,
        load_average_after=3.6,
    )
    if kind == "configure":
        return (
            StepSpec(
                role="configure",
                command="cmake -S . -B build -G Ninja",
                working_dir=source,
                result=0,
                time_start_ms=start_ms,
                duration_ms=272,
                cmake_content=content,
                host_load=load,
            ),
            StepSpec(
                role="generate",
                command="cmake -S . -B build -G Ninja",
                working_dir=source,
                result=0,
                time_start_ms=start_ms + 272,
                duration_ms=40,
                cmake_content=content,
            ),
        )
    if kind == "test":
        tests = tuple(
            StepSpec(
                role="test",
                command=f"{build}/c --{name}",
                working_dir=build,
                result=0,
                time_start_ms=start_ms + 10 + offset * 100,
                duration_ms=80,
                test_name=name,
                cmake_content=None,
            )
            for offset, name in enumerate(("fast", "slow"))
        )
        ctest = StepSpec(
            role="ctest",
            command=f"ctest --test-dir {build}",
            working_dir=source,
            result=0,
            time_start_ms=start_ms,
            duration_ms=300,
            cmake_content=content,
        )
        return (ctest, *tests)
    if kind == "install":
        return (
            StepSpec(
                role="cmakeInstall",
                command=f"cmake --install {build}",
                working_dir=source,
                result=0,
                time_start_ms=start_ms,
                duration_ms=5,
                cmake_content=content,
            ),
        )
    metrics = ProcessMetrics(max_rss_kib=27216, user_time_us=10889, system_time_us=9964)
    steps = [
        StepSpec(
            role="cmakeBuild",
            command=f"cmake --build {build}",
            working_dir=source,
            result=0,
            time_start_ms=start_ms,
            duration_ms=1500,
            cmake_content=content,
        )
    ]
    for offset, name in enumerate(("a", "b", "c")):
        start = start_ms + 100 + offset * 400
        steps.append(
            StepSpec(
                role="compile",
                command=f"cc -c gen_{name}.c -o {name}.o",
                working_dir=build,
                result=0,
                time_start_ms=start,
                duration_ms=24,
                target=name,
                target_labels=("core",) if name == "a" else (),
                outputs=(f"CMakeFiles/{name}.dir/gen_{name}.c.o",),
                output_sizes=(552 + offset,),
                source=f"{build}/gen_{name}.c",
                language="C",
                config="",
                cmake_content=content,
                process_metrics=metrics,
                host_load=load,
                extra={"futureField": offset} if name == "c" else {},
            )
        )
        steps.append(
            StepSpec(
                role="link",
                command=f"cc -o lib{name}.dylib {name}.o",
                working_dir=build,
                result=0,
                time_start_ms=start + 30,
                duration_ms=36,
                target=name,
                outputs=(f"lib{name}.dylib",),
                output_sizes=(33336,),
                language="C",
                config="",
                cmake_content=content,
                process_metrics=metrics,
            )
        )
    return tuple(steps)


def sample_pass(
    store: Store,
    build_dir: Path,
    *,
    kinds: tuple[str, ...] = ("configure", "build", "test"),
    start_ms: int = START_MS,
    content: str = CONTENT,
    labels: tuple[str, ...] = (),
) -> dict[str, str]:
    """Record one index per kind for a tree, ten seconds apart in pipeline order.

    The tree gets a :func:`fake_tree` cache if it has none. The configure's index
    carries the File API reply of :data:`SAMPLE_TARGETS`. Returns the stored
    operation ids by kind.
    """
    if not (build_dir / "CMakeCache.txt").is_file():
        fake_tree(build_dir)
    tree = build_dir.resolve()
    ids: dict[str, str] = {}
    for offset, kind in enumerate(("configure", "build", "test", "install")):
        if kind not in kinds:
            continue
        spec = IndexSpec(
            hook=HOOKS[kind],
            steps=sample_steps(kind, tree, start_ms=start_ms + offset * 10_000, content=content),
            targets=SAMPLE_TARGETS if kind == "configure" else None,
            edges=SAMPLE_EDGES if kind == "configure" else (),
            toolchains=(
                ToolchainSpec(
                    language="C",
                    compiler_id="AppleClang",
                    compiler_path="/usr/bin/cc",
                    compiler_version="21.0.0",
                ),
            )
            if kind == "configure"
            else (),
        )
        (operation,) = record_index(store, tree, spec, labels=labels).stored
        ids[kind] = operation.id
    return ids
