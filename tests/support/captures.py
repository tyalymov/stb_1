"""Stores filled the way the callback fills them, from CMake-shaped files the test writes.

The store keeps what CMake wrote and parses it when read, so a test that wants
known numbers in a store writes an index, its snippets, the content file and a
File API reply into a build tree of its own, and lets the real
:func:`longpole.capture.record` store them. :func:`sample_pass` does that for a
small chain project: a configure, a build and a test run by default, and an
install only when its ``kinds`` asks for one.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from longpole.capture import record
from longpole.cmake import fileapi
from longpole.jsonfields import Json
from longpole.store import ALL_KINDS, Operation, OperationKind, Store

CONTENT = "content/cmake-2026-12-01T00-00-00-0000.json"

START_MS = 1_796_083_201_000  # one second after the time in CONTENT's name

HOOKS = {
    "configure": "postGenerate",
    "build": "postCMakeBuild",
    "test": "postCTest",
    "install": "postCMakeInstall",
}

SYSTEM: dict[str, object] = {
    "OSName": "macOS",
    "OSVersion": "25.6.0",
    "hostname": "box",
    "processorName": "Apple M3",
    "numberOfLogicalCPU": 12,
    "numberOfPhysicalCPU": 12,
    "totalPhysicalMemory": 36864,
}


@dataclass(frozen=True, kw_only=True)
class TargetSpec:
    id: str
    name: str
    type: str
    artifacts: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class IndexSpec:
    hook: str
    steps: tuple[Json, ...]
    # Of a File API reply to write first.
    targets: tuple[TargetSpec, ...] | None = None
    # (dependent_id, dependency_id).
    edges: tuple[tuple[str, str], ...] = ()


def fake_tree(build_dir: Path) -> Path:
    """Make ``build_dir`` look configured: a ``CMakeCache.txt`` that names no ``ctest``.

    Returns the build tree with symlinks resolved, the spelling the store keeps.
    """
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / "CMakeCache.txt").write_text(
        "CMAKE_GENERATOR:INTERNAL=Ninja\n"
        f"CMAKE_HOME_DIRECTORY:INTERNAL={build_dir.parent}\n"
        "CMAKE_CACHE_MAJOR_VERSION:INTERNAL=4\n"
        "CMAKE_CACHE_MINOR_VERSION:INTERNAL=5\n"
        "CMAKE_CACHE_PATCH_VERSION:INTERNAL=0\n",
        encoding="utf-8",
    )
    return build_dir.resolve()


def record_index(
    store: Store, build_dir: Path, spec: IndexSpec, *, labels: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Write an index and its files into ``build_dir`` as CMake would, and record it.

    The snippets and the content files they name go into the tree's data
    directory, the reply into its File API reply directory. Like CMake, the index and
    its snippets are deleted once the callback returns; content files stay.
    """
    data = build_dir / ".cmake" / "instrumentation" / "v1" / "data"
    data.mkdir(parents=True, exist_ok=True)
    version: Json = {"major": 1, "minor": 2}
    names: list[str] = []
    for position, step in enumerate(spec.steps):
        name = f"{step['role']}-{position:03d}.json"
        (data / name).write_text(json.dumps({"version": version, **step}), encoding="utf-8")
        names.append(name)
        referenced = step.get("cmakeContent")
        content = data / referenced if isinstance(referenced, str) else None
        if content is not None and not content.exists():
            content.parent.mkdir(parents=True, exist_ok=True)
            content.write_text("{}", encoding="utf-8")
    index: Json = {
        "version": version,
        "buildDir": str(build_dir),
        "dataDir": str(data),
        "hook": spec.hook,
        "snippets": names,
        "staticSystemInformation": dict(SYSTEM),
    }
    if spec.targets is not None:
        _write_reply(fileapi.reply_dir(build_dir), spec, str(build_dir))
    index_path = data / "index.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    try:
        return record(index_path, store, labels=labels)
    finally:
        for name in (*names, index_path.name):
            (data / name).unlink(missing_ok=True)


def _write_reply(reply_dir: Path, spec: IndexSpec, build_dir: str) -> None:
    """A File API reply directory answering the shared query with the given graph."""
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
    index: Json = {
        "reply": {
            "codemodel-v2": {"kind": "codemodel", "jsonFile": "codemodel-v2.json"},
        }
    }
    for name, document in [
        ("codemodel-v2.json", codemodel),
        ("index-2026-10-31T00-00-00-0000.json", index),
    ]:
        (reply_dir / name).write_text(json.dumps(document), encoding="utf-8")


SAMPLE_TARGETS = (
    TargetSpec(id="a::@1", name="a", type="SHARED_LIBRARY", artifacts=("liba.dylib",)),
    TargetSpec(id="b::@1", name="b", type="SHARED_LIBRARY", artifacts=("libb.dylib",)),
    TargetSpec(id="c::@1", name="c", type="EXECUTABLE", artifacts=("c",)),
)

SAMPLE_EDGES = (("b::@1", "a::@1"), ("c::@1", "b::@1"), ("c::@1", "a::@1"))


def sample_steps(
    kind: str, build_dir: Path, *, start_ms: int = START_MS, content: str = CONTENT
) -> tuple[Json, ...]:
    """The snippets of one operation of a small chain project, starting at ``start_ms``.

    A configure is a ``configure`` and a ``generate``; a build is a ``cmakeBuild`` holding
    three compiles and three links; a test run is a ``ctest`` holding two tests; an install
    is one ``cmakeInstall``. Every optional field of a command is set somewhere in the build.
    The source tree is ``build_dir``'s parent.
    """
    build = str(build_dir)
    source = str(build_dir.parent)
    load = {
        "beforeHostMemoryUsed": 27907856.0,
        "afterHostMemoryUsed": 27908112.0,
        "beforeCPULoadAverage": 3.5,
        "afterCPULoadAverage": 3.6,
    }
    if kind == "configure":
        return (
            {
                "role": "configure",
                "command": "cmake -S . -B build -G Ninja",
                "workingDir": source,
                "result": 0,
                "timeStart": start_ms,
                "duration": 272,
                "cmakeContent": content,
                "dynamicSystemInformation": load,
            },
            {
                "role": "generate",
                "command": "cmake -S . -B build -G Ninja",
                "workingDir": source,
                "result": 0,
                "timeStart": start_ms + 272,
                "duration": 40,
                "cmakeContent": content,
            },
        )
    if kind == "test":
        tests: tuple[Json, ...] = tuple(
            {
                "role": "test",
                "command": f"{build}/c --{name}",
                "workingDir": build,
                "result": 0,
                "timeStart": start_ms + 10 + offset * 100,
                "duration": 80,
                "testName": name,
            }
            for offset, name in enumerate(("fast", "slow"))
        )
        ctest: Json = {
            "role": "ctest",
            "command": f"ctest --test-dir {build}",
            "workingDir": source,
            "result": 0,
            "timeStart": start_ms,
            "duration": 300,
            "cmakeContent": content,
        }
        return (ctest, *tests)
    if kind == "install":
        return (
            {
                "role": "cmakeInstall",
                "command": f"cmake --install {build}",
                "workingDir": source,
                "result": 0,
                "timeStart": start_ms,
                "duration": 5,
                "cmakeContent": content,
            },
        )
    metrics = {"maxRSS": 27216, "userTime": 10889, "systemTime": 9964}
    steps: list[Json] = [
        {
            "role": "cmakeBuild",
            "command": f"cmake --build {build}",
            "workingDir": source,
            "result": 0,
            "timeStart": start_ms,
            "duration": 1500,
            "cmakeContent": content,
        }
    ]
    for offset, name in enumerate(("a", "b", "c")):
        start = start_ms + 100 + offset * 400
        steps.append(
            {
                "role": "compile",
                "command": f"cc -c gen_{name}.c -o {name}.o",
                "workingDir": build,
                "result": 0,
                "timeStart": start,
                "duration": 24,
                "target": name,
                **({"targetLabels": ["core"]} if name == "a" else {}),
                "outputs": [f"CMakeFiles/{name}.dir/gen_{name}.c.o"],
                "outputSizes": [552 + offset],
                "source": f"{build}/gen_{name}.c",
                "language": "C",
                "config": "",
                "cmakeContent": content,
                "processMetrics": metrics,
                "dynamicSystemInformation": load,
                **({"futureField": offset} if name == "c" else {}),
            }
        )
        steps.append(
            {
                "role": "link",
                "command": f"cc -o lib{name}.dylib {name}.o",
                "workingDir": build,
                "result": 0,
                "timeStart": start + 30,
                "duration": 36,
                "target": name,
                "outputs": [f"lib{name}.dylib"],
                "outputSizes": [33336],
                "language": "C",
                "config": "",
                "cmakeContent": content,
                "processMetrics": metrics,
            }
        )
    return tuple(steps)


def all_operations(store: Store, kinds: Sequence[OperationKind] = ALL_KINDS) -> list[Operation]:
    """Key by key."""
    keys = store.keys()
    return [op for key in keys for op in store.operations_of(key, kinds)]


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
        )
        before = set(all_operations(store))
        record_index(store, tree, spec, labels=labels)
        (operation,) = set(all_operations(store)) - before
        ids[kind] = operation.id
    return ids
