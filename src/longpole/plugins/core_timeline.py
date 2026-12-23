"""The ``core.timeline`` plugin: every command with its times, grouped into actions, and the waits.

An exporter that draws a timeline, Perfetto above all, needs more than the
critical path: every command with its start and duration, how commands group
into actions, and which action waited for which. This section is that
projection of the execution graph, so an export can work from the report alone.
It reads the commands of ``ctx.run``, the ``action`` and ``target`` nodes and
the ``belongs_to`` and ``waited_for`` edges, and writes only its section.

The waits are the ``waited_for`` edges, so the plugin reads them and runs
after ``core.schedule``, their writer. If ``core.schedule`` fails, this plugin
is skipped and the report has no timeline.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates ``version.h``, built with clang. ``main.c`` includes
``version.h``:

    add_custom_command(OUTPUT version.h ...)
    add_library(util STATIC util.c)
    add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
    target_link_libraries(app PRIVATE util)
    add_test(NAME app_runs COMMAND app)

Before the plugin, the build session of the graph holds five actions, each
with a ``belongs_to`` edge to its target, and the ``waited_for`` edges between
them. ``@6890...`` is the File API id of the ``src`` directory, shortened:

    compile:util::@6890...:source:util.c   util  build:1
    link:util::@6890...                    util  build:2 build:3 build:4 build:5
    custom:build:version.h                 app   build:6
    compile:app::@6890...:source:main.c    app   build:7
    link:app::@6890...                     app   build:8

    compile:app::@6890...:source:main.c  --waited_for-->  custom:build:version.h
        compile main.c waits for custom command version.h, a command of its own target
    custom:build:version.h  --waited_for-->  link:util::@6890...
        app links util (CMakeLists.txt:9 target_link_libraries); custom command
        version.h is a command of app
    link:app::@6890...  --waited_for-->  compile:app::@6890...:source:main.c
        link app reads CMakeFiles/app.dir/main.c.o, written by compile main.c
    link:app::@6890...  --waited_for-->  link:util::@6890...
        app links util (CMakeLists.txt:9 target_link_libraries)
    link:util::@6890...  --waited_for-->  compile:util::@6890...:source:util.c
        link libutil.a reads CMakeFiles/util.dir/util.c.o, written by compile util.c

After the plugin, the ``core.timeline`` section has ``targets`` (``app``,
``util``) and one entry per session. The build session, with each start shown
here as milliseconds after the session start (the section holds epoch
milliseconds, and the full ``argv``, ``outputs`` and ``metrics`` of each command):

    build  start_ms 1797987859860
    |-- commands   id       role         start  duration  outputs
    |              build:0  cmakeBuild       0       292
    |              build:1  compile         23        26  CMakeFiles/util.dir/util.c.o 512
    |              build:2  link            67         9  libutil.a 0
    |              build:3  link            87        32  libutil.a 696
    |              build:4  link           130        16  libutil.a 696
    |              build:5  link           157        10  libutil.a 696
    |              build:6  custom         182         9  version.h 18
    |              build:7  compile        205        29  CMakeFiles/app.dir/main.c.o 576
    |              build:8  link           249        37  app 16880
    |-- actions    kind     target  name       commands
    |              compile  util    util.c     build:1
    |              link     util    libutil.a  build:2 build:3 build:4 build:5
    |              custom   app     version.h  build:6
    |              compile  app     main.c     build:7
    |              link     app     app        build:8
    `-- waits      the five ``waited_for`` edges above, in that order, as waiter,
                   waited and reason

The other sessions follow. The configure session has its two commands and no
actions. The test session has ``test:0`` (``ctest``), ``test:1`` and the action
``test:app_runs`` of target ``app``, whose wait points into the build session:

    test:app_runs  --waited_for-->  link:app::@6890...
        test app_runs reads app, written by link app

The install session has ``install:0`` and the action ``install``, of no target.

The rules behind it:

* Every command is on the timeline, wrappers included, so an exporter can draw
  the whole session. A session's commands are ordered by start, then by id.
* An action is named the way :mod:`longpole.plugins.core_critical_path` names
  it: a compile by its source, a test by its name, others by their outputs.
  Its target is the target of its first ``belongs_to`` edge, by name.
* A wait goes to the session of its waiter. The action it waited for may
  belong to an earlier session.
* ``targets`` lists the targets of the project, imported ones left out.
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
