"""The analysis steps of the core: the schedule, then one module per report section.

:func:`run` calls them in a fixed order. ``schedule`` adds to the graph what
each action waited for; each other module reads the graph and gives the data of
one section through its ``section(graph, *, top)``, which :func:`run` stores
under the module's ``ID`` with its ``SECTION_VERSION``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from longpole.core.analysis import (
    critical_path,
    schedule,
    sizes,
    summary,
    tests,
    timeline,
    utilization,
)
from longpole.report import Section, section_json

if TYPE_CHECKING:
    from longpole.graph import ExecutionGraph

_SECTIONS = (critical_path, summary, sizes, tests, timeline, utilization)
"""The section modules, in the order they run; none reads another's section."""


def run(graph: ExecutionGraph, *, top: int) -> tuple[dict[str, Section], tuple[str, ...]]:
    """Add the waits to the graph, then write every core section.

    Args:
        graph: The graph after the core graph steps and the plugins.
        top: How many entries a "slowest ..." list holds.

    Returns:
        The sections by id, and the warnings of the schedule, each after ``schedule: ``.
    """
    warnings = schedule.add_waits(graph)
    sections = {
        module.ID: Section(
            version=module.SECTION_VERSION, data=section_json(module.section(graph, top=top))
        )
        for module in _SECTIONS
    }
    return sections, tuple(f"schedule: {warning}" for warning in warnings)
