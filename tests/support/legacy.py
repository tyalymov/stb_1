"""Model-based views of the spec captures, for the tests of the old capture-based path.

Everything here goes away with ``Capture``, ``Step`` and ``read_capture``.
"""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

from longpole.cmake import fileapi, snippets
from longpole.env import collect
from longpole.model import (
    Capture,
    Graph,
    Manifest,
    Step,
    TargetNode,
    Toolchain,
    new_capture_id,
)
from tests.support.captures import CaptureSpec, StepSpec
from tests.support.captures import sample_capture as sample_spec
from tests.support.cmake import CapturedIndex


def _step(spec: StepSpec) -> Step:
    """The model step with the spec's fields."""
    return Step(**{field.name: getattr(spec, field.name) for field in fields(StepSpec)})


def capture_of(spec: CaptureSpec) -> Capture:
    """The capture a read of the spec's dump gives back."""
    graph = None
    if spec.targets is not None:
        graph = Graph(
            source="file-api",
            targets=tuple(
                TargetNode(
                    id=t.id, name=t.name, type=t.type, artifacts=t.artifacts, sources=t.sources
                )
                for t in spec.targets
            ),
            edges=spec.edges,
        )
    return Capture(
        capture_id=spec.capture_id,
        manifest=spec.manifest,
        data_version=spec.data_version,
        steps=tuple(_step(step) for step in spec.steps),
        graph=graph,
        toolchains=tuple(
            Toolchain(
                language=t.language,
                compiler_id=t.compiler_id,
                compiler_path=t.compiler_path,
                compiler_version=t.compiler_version,
            )
            for t in spec.toolchains
        ),
        system=snippets.system_info_from_static(spec.system) if spec.system is not None else None,
    )


def sample_capture(
    *,
    capture_id: str = "20261031T120000.000Z-abc123",
    labels: tuple[str, ...] = (),
    build_dir: str = "/work/project/build",
    with_graph: bool = True,
    with_system: bool = True,
) -> Capture:
    """The model capture of :func:`tests.support.captures.sample_capture`."""
    return capture_of(
        sample_spec(
            capture_id=capture_id,
            labels=labels,
            build_dir=build_dir,
            with_graph=with_graph,
            with_system=with_system,
        )
    )


def capture_from_stub(capture: CapturedIndex, build_dir: Path) -> Capture:
    """Assemble a run from an index the callback stub saved, the way a store read would."""
    index = snippets.read_index(
        capture.directory / "index.json", data_dir=capture.directory / "snippets"
    )
    reply = fileapi.read_reply(fileapi.reply_dir(build_dir))
    return Capture(
        capture_id=new_capture_id(datetime.now(UTC)),
        manifest=Manifest(
            tool_version="test",
            hook=index.hook,
            build_dir=str(index.build_dir),
            environment=collect(build_dir),
        ),
        data_version=index.version,
        steps=snippets.read_steps(index),
        graph=fileapi.graph_from_reply(reply) if reply is not None else None,
        toolchains=fileapi.toolchains_from_reply(reply) if reply is not None else (),
        system=index.system,
    )
