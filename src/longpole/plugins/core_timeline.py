"""The ``core.timeline`` plugin: every command with its times, grouped into actions, and the waits.

An exporter that draws a timeline, Perfetto above all, needs more than the
critical path: every command with its start and duration, how commands group
into actions, and which action waited for which. This section is that
projection of the execution graph, so an export can work from the report alone.

The waits are the ``waited_for`` edges, so the plugin reads them and runs
after ``core.schedule``, their writer. If ``core.schedule`` fails, this plugin
is skipped and the report has no timeline.
"""

from __future__ import annotations

from dataclasses import dataclass

from longpole import __version__
from longpole.graphtypes import ActionNode, TargetNode
from longpole.model import ProcessMetrics
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.plugins.core_critical_path import describe
from longpole.run import Command, Output, Session, SessionKind

ID = "core.timeline"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""


@dataclass(frozen=True, kw_only=True)
class TimedCommand:
    """One command on the timeline.

    Attributes:
        id: Command id, as in the run.
        role: Its role, wrapper roles included.
        start_ms: Start, epoch milliseconds.
        duration_ms: How long it ran.
        result: Exit status, or ``None``.
        argv: The command line split into arguments, when known.
        outputs: Files it wrote, with sizes.
        metrics: Resource usage, when CMake recorded it.
    """

    id: str
    role: str
    start_ms: int
    duration_ms: int
    result: int | None
    argv: tuple[str, ...] | None
    outputs: tuple[Output, ...]
    metrics: ProcessMetrics | None


@dataclass(frozen=True, kw_only=True)
class TimedAction:
    """An action of the graph, as a group of commands.

    Attributes:
        id: Action id.
        kind: What it was: compile, link, custom, test or install.
        target: Name of the target it belongs to, if any.
        name: A source path, the output files or a test name.
        commands: Ids of its commands, in the order they ran.
    """

    id: str
    kind: str
    target: str | None
    name: str
    commands: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Wait:
    """One action waiting for another.

    Attributes:
        waiter: Id of the action that waited.
        waited: Id of the action it waited for; it may belong to an earlier session.
        reason: Why, in a sentence.
    """

    waiter: str
    waited: str
    reason: str


@dataclass(frozen=True, kw_only=True)
class SessionTimeline:
    """The commands and actions of one session.

    Attributes:
        kind: Kind of the session.
        start_ms: Start of its first command, epoch milliseconds.
        commands: Every command of the session, wrappers included, by start.
        actions: The session's actions, in the order they started.
        waits: The waits whose waiter is one of these actions.
    """

    kind: SessionKind
    start_ms: int
    commands: tuple[TimedCommand, ...]
    actions: tuple[TimedAction, ...]
    waits: tuple[Wait, ...]


@dataclass(frozen=True, kw_only=True)
class TimelineData:
    """The data of the ``core.timeline`` section.

    Attributes:
        targets: Names of the targets, for an exporter that groups by target.
        sessions: Every session, in pipeline order.
    """

    targets: tuple[str, ...]
    sessions: tuple[SessionTimeline, ...]


class CoreTimeline:
    """Plugin that writes the ``core.timeline`` section.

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
    reads: tuple[str, ...] = ("action", "target", "belongs_to", "waited_for")
    writes: tuple[str, ...] = ("section:core.timeline",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Project the commands, actions and waits of every session."""
        run = ctx.run
        commands = {c.id: c for c in run.commands}
        names = {t.id: t.name for t in run.targets.nodes}
        targets = {t.id: t for t in ctx.nodes("target") if isinstance(t, TargetNode)}
        owners: dict[str, str] = {}
        for edge in ctx.edges("belongs_to"):
            target = targets.get(edge.target)
            if target is not None:
                owners.setdefault(edge.source, names.get(target.target, target.target))
        actions = [a for a in ctx.nodes("action") if isinstance(a, ActionNode)]
        kinds = {a.id: a.session for a in actions}
        timed = {a.id: _action(a, commands, owners.get(a.id)) for a in actions}
        waits = [
            Wait(waiter=e.source, waited=e.target, reason=e.reason.text)
            for e in ctx.edges("waited_for")
            if e.source in timed and e.target in timed
        ]
        ctx.set_section(
            TimelineData(
                targets=tuple(t.name for t in run.targets.nodes if not t.imported),
                sessions=tuple(
                    _session(
                        s,
                        run.commands,
                        [timed[a.id] for a in actions if a.session == s.kind],
                        [w for w in waits if kinds[w.waiter] == s.kind],
                    )
                    for s in run.sessions
                ),
            ),
            version=SECTION_VERSION,
        )
        return ()


def _action(action: ActionNode, commands: dict[str, Command], target: str | None) -> TimedAction:
    """An action with its target's name and a name a person looks for."""
    return TimedAction(
        id=action.id,
        kind=action.kind,
        target=target,
        name=describe(action, commands)[0],
        commands=action.commands,
    )


def _session(
    session: Session,
    commands: tuple[Command, ...],
    actions: list[TimedAction],
    waits: list[Wait],
) -> SessionTimeline:
    """One session's timeline, its commands ordered by start then id."""
    own = sorted(
        (c for c in commands if c.session == session.kind), key=lambda c: (c.start_ms, c.id)
    )
    return SessionTimeline(
        kind=session.kind,
        start_ms=session.start_ms,
        commands=tuple(
            TimedCommand(
                id=c.id,
                role=c.role,
                start_ms=c.start_ms,
                duration_ms=c.duration_ms,
                result=c.result,
                argv=c.argv,
                outputs=c.outputs,
                metrics=c.metrics,
            )
            for c in own
        ),
        actions=tuple(actions),
        waits=tuple(waits),
    )


PLUGIN = CoreTimeline()
"""The core.timeline plugin."""
