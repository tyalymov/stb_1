"""The analysis steps of the core: the schedule, then one module per report section.

:func:`run` calls them in a fixed order. ``schedule`` adds to the graph what
each action waited for; each other module reads the graph and gives the data of
one section through its ``section(graph)``, which :func:`run` stores under
the module's ``ID`` with its ``SECTION_VERSION``. A section with a "slowest
..." list also takes ``top``.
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


def run(graph: ExecutionGraph, *, top: int) -> tuple[dict[str, Section], tuple[str, ...]]:
    """Add the waits to the graph, then write every core section.

    ``graph`` is the graph after the core graph steps and the plugins; ``top``
    is how many entries a "slowest ..." list holds. No section reads another.

    Returns:
        The sections by id, and the warnings of the schedule, each after ``schedule: ``.
    """
    warnings = schedule.add_waits(graph)
    sections = {
        critical_path.ID: _stored(
            critical_path.SECTION_VERSION, critical_path.section(graph, top=top)
        ),
        summary.ID: _stored(summary.SECTION_VERSION, summary.section(graph, top=top)),
        sizes.ID: _stored(sizes.SECTION_VERSION, sizes.section(graph, top=top)),
        tests.ID: _stored(tests.SECTION_VERSION, tests.section(graph, top=top)),
        timeline.ID: _stored(timeline.SECTION_VERSION, timeline.section(graph)),
        utilization.ID: _stored(utilization.SECTION_VERSION, utilization.section(graph)),
    }
    return sections, tuple(f"schedule: {warning}" for warning in warnings)


def _stored(version: int, data: object) -> Section:
    """The section of a step's data, as plain JSON."""
    return Section(version=version, data=section_json(data))
