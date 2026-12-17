"""Ready-made captures for tests, and the raw files a store needs to hold one.

A dump keeps what CMake wrote and is parsed when read, so a test that wants
a capture with known numbers in a store has to produce CMake-shaped files for
it. The specs below say what to write; :func:`raw_files` turns one into an
index, one snippet per step and a File API reply for the target graph.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from longpole import dump
from longpole.cmake import fileapi
from longpole.jsonfields import Json
from longpole.model import (
    DataVersion,
    Environment,
    HostLoad,
    Manifest,
    PluginStatus,
    ProcessMetrics,
)
from longpole.plugins import core_cmake
from longpole.store import Store


@dataclass(frozen=True, kw_only=True)
class StepSpec:
    """One snippet to write: the fields the writer uses, named as the snippet spells them."""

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
    cmake_content: str | None = None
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
class CaptureSpec:
    """A capture to put in a store.

    Attributes:
        capture_id: Name of the dump directory.
        manifest: What goes in ``manifest.json``.
        data_version: Version the index and snippets claim.
        steps: One snippet each, in index order.
        targets: Targets of the reply, or ``None`` for a capture without one.
        edges: ``(dependent_id, dependency_id)`` pairs over the target ids.
        toolchains: Compilers of the reply.
        system: The index's ``staticSystemInformation``, or ``None``.
    """

    capture_id: str
    manifest: Manifest
    data_version: DataVersion
    steps: tuple[StepSpec, ...]
    targets: tuple[TargetSpec, ...] | None = None
    edges: tuple[tuple[str, str], ...] = ()
    toolchains: tuple[ToolchainSpec, ...] = ()
    system: dict[str, object] | None = None


@dataclass(frozen=True, kw_only=True)
class RawFiles:
    """What :func:`raw_files` wrote: what ``core_cmake.copy_index`` takes.

    Attributes:
        index: The index file.
        data_dir: Directory the index's snippet names are relative to.
        snippets: The snippet files, in index order.
        reply_dir: A File API reply directory, or ``None`` for a capture without one.
    """

    index: Path
    data_dir: Path
    snippets: tuple[Path, ...]
    reply_dir: Path | None


def raw_files(run: CaptureSpec, directory: Path) -> RawFiles:
    """Write a run back out as the files CMake would have produced for it."""
    snippet_dir = directory / "snippets"
    snippet_dir.mkdir(parents=True, exist_ok=True)
    version = run.data_version
    paths: list[Path] = []
    for position, step in enumerate(run.steps):
        path = snippet_dir / f"{step.role}-{position:03d}.json"
        path.write_text(json.dumps(_snippet(step, version)), encoding="utf-8")
        paths.append(path)
    index: Json = {
        "version": {"major": version.major, "minor": version.minor},
        "buildDir": run.manifest.build_dir,
        "dataDir": str(snippet_dir),
        "hook": run.manifest.hook,
        "snippets": [path.name for path in paths],
    }
    if run.system is not None:
        index["staticSystemInformation"] = dict(run.system)
    index_path = directory / "index.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    reply_dir = None
    if run.targets is not None:
        reply_dir = directory / "reply"
        _write_reply(reply_dir, run, run.manifest.build_dir)
    return RawFiles(
        index=index_path, data_dir=snippet_dir, snippets=tuple(paths), reply_dir=reply_dir
    )


def write_capture(store: Store, run: CaptureSpec) -> Path:
    """Put a run into a store the way the callback would, from synthesised raw files."""
    return store.write(run.capture_id, lambda directory: _fill(directory, run))


def write_dump(directory: Path, run: CaptureSpec) -> Path:
    """Write a run's dump straight to ``directory``, outside any store."""
    directory.mkdir(parents=True)
    dump.write_manifest(directory, _fill(directory, run))
    return directory


def _fill(directory: Path, run: CaptureSpec) -> Manifest:
    """Copy a run's synthesised raw files into a dump directory and return its manifest."""
    with tempfile.TemporaryDirectory() as scratch:
        files = raw_files(run, Path(scratch))
        raw = core_cmake.raw_dir(directory)
        core_cmake.copy_index(
            files.index,
            files.data_dir,
            raw,
            snippets=tuple(path.name for path in files.snippets),
        )
        if files.reply_dir is not None:
            core_cmake.copy_reply(files.reply_dir, raw)
    return run.manifest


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


def _write_reply(reply_dir: Path, run: CaptureSpec, build_dir: str) -> None:
    """A File API reply directory answering our client with the given graph."""
    reply_dir.mkdir(parents=True, exist_ok=True)
    entries: list[Json] = []
    for position, target in enumerate(run.targets or ()):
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
                        for dependent, dependency in run.edges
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
    for toolchain in run.toolchains:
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


def sample_capture(
    *,
    capture_id: str = "20261031T120000.000Z-abc123",
    labels: tuple[str, ...] = (),
    build_dir: str = "/work/project/build",
    with_graph: bool = True,
    with_system: bool = True,
) -> CaptureSpec:
    """A capture resembling a small chain build: configure, three compiles, three links.

    Every optional field of the model is exercised somewhere in the run so a
    round trip through raw files and the store covers them all.
    """
    metrics = ProcessMetrics(max_rss_kib=27216, user_time_us=10889, system_time_us=9964)
    load = HostLoad(
        memory_used_before_kib=27907856.0,
        memory_used_after_kib=27908112.0,
        load_average_before=3.5,
        load_average_after=3.6,
    )
    steps = [
        StepSpec(
            role="configure",
            command="cmake -S . -B build -G Ninja",
            working_dir="/work/project",
            result=0,
            time_start_ms=1_700_000_000_000,
            duration_ms=272,
            cmake_content="content/cmake-1.json",
            host_load=load,
        )
    ]
    for offset, name in enumerate(("a", "b", "c")):
        start = 1_700_000_001_000 + offset * 400
        steps.append(
            StepSpec(
                role="compile",
                command=f"cc -c gen_{name}.c -o {name}.o",
                working_dir=build_dir,
                result=0,
                time_start_ms=start,
                duration_ms=24,
                target=name,
                target_labels=("core",) if name == "a" else (),
                outputs=(f"CMakeFiles/{name}.dir/gen_{name}.c.o",),
                output_sizes=(552 + offset,),
                source=f"{build_dir}/gen_{name}.c",
                language="C",
                config="",
                process_metrics=metrics,
                host_load=load,
                extra={"futureField": offset} if name == "c" else {},
            )
        )
        steps.append(
            StepSpec(
                role="link",
                command=f"cc -o lib{name}.dylib {name}.o",
                working_dir=build_dir,
                result=0,
                time_start_ms=start + 30,
                duration_ms=36,
                target=name,
                outputs=(f"lib{name}.dylib",),
                output_sizes=(33336,),
                language="C",
                config="",
                process_metrics=metrics,
            )
        )
    steps.append(
        StepSpec(
            role="build",
            command=None,
            working_dir="/work/project",
            result=None,
            time_start_ms=1_700_000_000_900,
            duration_ms=1506,
        )
    )
    targets = (
        TargetSpec(id="a::@1", name="a", type="SHARED_LIBRARY", artifacts=("liba.dylib",)),
        TargetSpec(id="b::@1", name="b", type="SHARED_LIBRARY", artifacts=("libb.dylib",)),
        TargetSpec(id="c::@1", name="c", type="EXECUTABLE", artifacts=("c",)),
    )
    edges = (("b::@1", "a::@1"), ("c::@1", "b::@1"), ("c::@1", "a::@1"))
    system: dict[str, object] = {
        "OSName": "macOS",
        "OSVersion": "25.6.0",
        "hostname": "box",
        "processorName": "Apple M3",
        "numberOfLogicalCPU": 12,
        "numberOfPhysicalCPU": 12,
        "totalPhysicalMemory": 36864,
    }
    manifest = Manifest(
        tool_version="0.0.1.dev0",
        hook="postCMakeBuild",
        build_dir=build_dir,
        environment=Environment(
            cmake_version="4.5.0",
            generator="Ninja",
            cpu_count=12,
            ccache={"cache_hit_direct": "12"},
        ),
        labels=labels,
        plugins=(
            PluginStatus(
                id="core.cmake",
                version="0.0.1.dev0",
                status="ok",
                elapsed_ms=37,
                warnings=("tests not listed: no ctest",),
            ),
        ),
    )
    return CaptureSpec(
        capture_id=capture_id,
        manifest=manifest,
        data_version=DataVersion(major=1, minor=2),
        steps=tuple(steps),
        targets=targets if with_graph else None,
        edges=edges if with_graph else (),
        toolchains=(
            ToolchainSpec(
                language="C",
                compiler_id="AppleClang",
                compiler_path="/usr/bin/cc",
                compiler_version="21.0.0",
            ),
        )
        if with_graph
        else (),
        system=system if with_system else None,
    )


def sample_pass(
    store: Store,
    *,
    build_dir: str = "/work/project/build",
    kinds: tuple[str, ...] = ("configure", "build", "test"),
    first_second: int = 1,
    labels: tuple[str, ...] = (),
) -> dict[str, str]:
    """Store one capture per kind for a tree, captured one second apart, oldest first.

    Every capture holds the steps of :func:`sample_capture`; the configure one
    also keeps a File API reply. Returns the capture ids by kind.
    """
    hooks = {
        "configure": "postGenerate",
        "build": "postCMakeBuild",
        "test": "postCTest",
        "install": "postCMakeInstall",
    }
    ids: dict[str, str] = {}
    for offset, kind in enumerate(kinds):
        capture_id = f"20261201T0000{first_second + offset:02d}.000Z-{kind[:3]}001"
        base = sample_capture(
            capture_id=capture_id,
            build_dir=build_dir,
            labels=labels,
            with_graph=kind == "configure",
        )
        manifest = replace(base.manifest, hook=hooks[kind])
        write_capture(store, replace(base, manifest=manifest))
        ids[kind] = capture_id
    return ids
