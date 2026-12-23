"""Step 2 of the graph: tie each custom action to its targets."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from longpole.graphtypes import ActionNode, Reason
from longpole.paths import RootedPath

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph

_RULE = ".rule"
"""Suffix of the file CMake lists as a source for the output of a custom command."""


def add_custom_targets(
    graph: ExecutionGraph, actions: Sequence[ActionNode], warnings: list[str]
) -> None:
    """Add a ``belongs_to`` edge from each custom action to its targets.

    The snippet of a ``PRE_BUILD``, ``PRE_LINK`` or ``POST_BUILD`` command
    names its target: that gives a measured edge, and nothing is matched for
    the action. Otherwise the action is matched to every target that lists one
    of its outputs as a generated source, or lists ``<output>.rule`` as a
    source (for a custom target with the output in ``DEPENDS`` this is the only
    trace). A target name that the run lacks or that several targets share
    gives a warning and no edge. Imported targets are skipped.
    """
    by_name: dict[str, list[str]] = {}
    listed: dict[RootedPath, list[str]] = {}
    ruled: dict[RootedPath, list[str]] = {}
    for target in graph.run.targets.nodes:
        if target.imported:
            continue
        by_name.setdefault(target.name, []).append(target.id)
        for source in target.sources:
            if source.generated:
                listed.setdefault(source.path, []).append(target.id)
            if source.path.path.endswith(_RULE):
                output = RootedPath(root=source.path.root, path=source.path.path[: -len(_RULE)])
                ruled.setdefault(output, []).append(target.id)
    notes: dict[str, None] = {}
    for action in actions:
        if action.kind != "custom":
            continue
        named = next(
            (graph.command(c) for c in action.commands if graph.command(c).target is not None), None
        )
        if named is not None and named.target is not None:
            ids = by_name.get(named.target, [])
            if not ids:
                notes[f"{named.id} names target {named.target}, which the run lacks"] = None
            elif len(ids) > 1:
                notes[f"target name {named.target} belongs to several targets"] = None
            else:
                graph.add_edge(
                    "belongs_to",
                    action.id,
                    graph.target(ids[0]),
                    origin="measured",
                    reason=Reason(
                        text=f"{named.id} names target {named.target}",
                        facts=(f"command:{named.id}",),
                    ),
                )
            continue
        matched = dict.fromkeys(fid for output in action.outputs for fid in listed.get(output, []))
        for fid in matched:
            graph.add_edge(
                "belongs_to",
                action.id,
                graph.target(fid),
                origin="matched",
                reason=Reason(
                    text=f"{action.id} makes a generated source of target {fid}",
                    facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                ),
            )
        by_rule: dict[str, RootedPath] = {}
        for output in action.outputs:
            for fid in ruled.get(output, []):
                if fid not in matched:
                    by_rule.setdefault(fid, output)
        for fid, output in by_rule.items():
            graph.add_edge(
                "belongs_to",
                action.id,
                graph.target(fid),
                origin="matched",
                reason=Reason(
                    text=(
                        f"{action.id} makes {output.path}, and target {fid} "
                        f"lists {output.path}{_RULE} as a source"
                    ),
                    facts=(f"command:{action.commands[0]}", f"target:{fid}"),
                ),
            )
    warnings.extend(notes)
