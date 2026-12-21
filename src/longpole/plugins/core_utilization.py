"""The ``core.utilization`` plugin: how many commands ran at once, and for how much of the session.

A build with sixty cores and a parallelism of two is waiting on its
dependency chain, not on hardware; a build whose parallelism sits at the
core count is waiting on hardware. Telling the two apart needs the timeline
of concurrent commands, which the start and end times of the leaf commands
give directly. Wrapper commands (``cmakeBuild`` and friends) enclose the
others and are left out, as they are everywhere else.

One entry is made for each session that ran leaf commands, apart from the
configure session: CMake's configure step is serial by nature, and a
recommendation about its cores would mislead. A command with no measurable
duration takes no time and is left out. The plugin reads commands and
sessions only, so it needs no other plugin.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from longpole import __version__
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import WRAPPER_ROLES, Command, Session, SessionKind

ID = "core.utilization"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""


@dataclass(frozen=True, kw_only=True)
class SessionUtilization:
    """Parallelism of one session over time.

    Attributes:
        kind: Kind of the session.
        cpu_count: Logical cores of the machine that ran it, when CMake's
            host description gave them.
        peak_parallelism: Most leaf commands running at the same moment.
        average_parallelism: Commands running on average, weighted by time,
            over the moments when at least one command ran.
        active_ms: Time during which at least one leaf command ran.
        idle_ms: Time between the first leaf command's start and the last
            one's end during which nothing ran: the build tool was deciding
            what to do next, or waiting on something outside the measured commands.
        tail_ms: Part of ``active_ms`` with exactly one command running. A long
            tail is a dependency chain the build could not parallelise.
        recommendation: One or two sentences with the numbers in them.
    """

    kind: SessionKind
    cpu_count: int | None
    peak_parallelism: int
    average_parallelism: float
    active_ms: int
    idle_ms: int
    tail_ms: int
    recommendation: str

    @property
    def tail_share(self) -> float:
        """Fraction of the active time spent on a single command; 0 when nothing ran."""
        return self.tail_ms / self.active_ms if self.active_ms else 0.0


@dataclass(frozen=True, kw_only=True)
class UtilizationData:
    """The data of the ``core.utilization`` section.

    Attributes:
        sessions: One entry for each session that ran leaf commands, in pipeline
            order; the configure session has none.
    """

    sessions: tuple[SessionUtilization, ...]


class CoreUtilization:
    """Plugin that writes the ``core.utilization`` section.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        reads: Data types the plugin reads.
        writes: Data types the plugin writes.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ("section:core.utilization",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Sweep the leaf commands of each session."""
        found: list[SessionUtilization] = []
        for session in ctx.run.sessions:
            leaves = [
                c
                for c in ctx.run.commands
                if c.session == session.kind and c.role not in WRAPPER_ROLES and c.duration_ms > 0
            ]
            if session.kind != "configure" and leaves:
                found.append(_utilization(session, leaves))
        ctx.set_section(UtilizationData(sessions=tuple(found)), version=SECTION_VERSION)
        return ()


def _utilization(session: Session, leaves: Sequence[Command]) -> SessionUtilization:
    """Measure the parallelism of a session's leaf commands."""
    cpu_count = session.host.logical_cpus if session.host is not None else None
    peak, active, idle, tail, weighted = _sweep(leaves)
    average = weighted / active
    return SessionUtilization(
        kind=session.kind,
        cpu_count=cpu_count,
        peak_parallelism=peak,
        average_parallelism=average,
        active_ms=active,
        idle_ms=idle,
        tail_ms=tail,
        recommendation=_recommend(cpu_count, peak, average, tail / active),
    )


def _sweep(commands: Sequence[Command]) -> tuple[int, int, int, int, float]:
    """Walk the timeline of command starts and ends."""
    events: list[tuple[int, int]] = []
    for command in commands:
        events.append((command.start_ms, 1))
        events.append((command.start_ms + command.duration_ms, -1))
    # Ends sort before starts at the same instant, so a command that begins the
    # moment another finishes does not count as overlapping it.
    events.sort(key=lambda event: (event[0], event[1]))
    peak = active = idle = tail = 0
    weighted = 0.0
    running = 0
    previous: int | None = None
    for moment, change in events:
        if previous is not None:
            elapsed = moment - previous
            if running > 0:
                active += elapsed
                weighted += running * elapsed
                if running == 1:
                    tail += elapsed
            else:
                idle += elapsed
        running += change
        peak = max(peak, running)
        previous = moment
    return peak, active, idle, tail, weighted


def _recommend(cpu_count: int | None, peak: int, average: float, tail_share: float) -> str:
    """Put the numbers into sentences."""
    tail = f"{tail_share:.0%} of the active time ran a single command."
    if cpu_count is None:
        return f"Peak {peak} concurrent commands, {average:.1f} on average. {tail}"
    if peak >= cpu_count:
        return (
            f"At its peak {peak} commands ran at once on {cpu_count} cores ({average:.1f} on "
            f"average), so more jobs would not help on this machine. {tail}"
        )
    return (
        f"At most {peak} of {cpu_count} cores were busy at once ({average:.1f} on average): "
        f"either the job count was below the core count, or there was no more independent "
        f"work. {tail}"
    )


PLUGIN = CoreUtilization()
"""The core.utilization plugin."""
