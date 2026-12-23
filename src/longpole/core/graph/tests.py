"""Step 5 of the graph: tie each test to its add_test line and to the program it runs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath
from longpole.run import TestDefinition

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph


def add_test_edges(
    graph: ExecutionGraph, actions: Sequence[ActionNode], warnings: list[str]
) -> None:
    """Tie each test action to its ``add_test`` line and to the target whose program it runs.

    Both come from the test listing in ``graph.run``. ``defined_in`` to the
    ``CMakeLists.txt`` of the ``add_test`` call is measured. ``belongs_to``
    the target and ``reads`` of its file are matched when the test's program
    is an artifact of a target; a test that runs a script or a system tool gets
    neither. A test that ran but is not in the listing gives a warning.
    """
    definitions: dict[str, TestDefinition] = {}
    for definition in graph.run.tests:
        definitions.setdefault(definition.name, definition)
    owners: dict[RootedPath, list[str]] = {}
    for node in graph.run.targets.nodes:
        if not node.imported:
            for artifact in node.artifacts:
                owners.setdefault(artifact, []).append(node.id)
    for action in actions:
        if action.kind != "test" or action.test is None:
            continue
        definition = definitions.get(action.test)
        if definition is None:
            warnings.append(f"test {action.test} ran but is not in the test listing")
            continue
        fact = f"test:{definition.name}"
        if definition.defined_at:
            frame = definition.defined_at[0]
            graph.add_edge(
                "defined_in",
                action.id,
                graph.file(frame.file),
                origin="measured",
                reason=Reason(
                    text=f"the test listing puts add_test at {frame.file.path}:{frame.line}",
                    facts=(fact,),
                    at=(frame,),
                ),
            )
        program = definition.program
        if program is None or program not in owners:
            continue
        graph.add_edge(
            "reads",
            graph.file(program),
            action.id,
            origin="matched",
            kind="explicit",
            reason=Reason(
                text=f"test {definition.name} runs {program.path}",
                facts=(fact,),
                at=definition.defined_at[:1],
            ),
        )
        for fid in owners[program]:
            graph.add_edge(
                "belongs_to",
                action.id,
                graph.target(fid),
                origin="matched",
                reason=Reason(
                    text=f"test {definition.name} runs {program.path}, an artifact of {fid}",
                    facts=(fact, f"target:{fid}"),
                    at=definition.defined_at[:1],
                ),
            )
