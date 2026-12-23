"""The ``core.critical_path`` plugin: the longest chain of actions that waited for each other.

A build runs independent work side by side, so adding up durations says little
about wall-clock time. What does is the longest chain of actions that had to
wait for each other: with any number of cores the session cannot end before that
chain does. The plugin finds the chain over the ``waited_for`` edges that
``core.schedule`` modeled, one chain for each session that ran actions (a build,
a test run, an install), and says why each link waited for the one before. It
reads the actions, their targets and the waits, and writes the
``core.critical_path`` section of the report.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates version.h (included by main.c), built with clang and
analyzed with ``longpole analyze --store store --plugins 'core.*,clang'``. The
plugin reads the build actions, each with its span in ms after
``cmake --build`` started, and the ``waited_for`` edges of
:mod:`longpole.plugins.core_schedule` between them. ``@6890...`` is the File
API id of the ``src`` directory, shortened:

    action                                start   end  waited_for
    compile:util::@6890...:source:util.c     23    49  -
    link:util::@6890...                      67   167  compile util.c
    custom:build:version.h                  182   191  link util
    compile:app::@6890...:source:main.c     205   234  custom version.h
    link:app::@6890...                      249   286  compile main.c, link util

The test session has ``test:app_runs`` (426 to 682), and its edge to the link
of app crosses into the build session, so it is left out. The install session
has ``install`` (798 to 802). A link of a chain weighs its action's span. Of
the two waits of the app link, compile main.c finishes later on the chain
(26 + 100 + 9 + 29 = 164 ms against 126 ms), so the chain goes through it.

The section it writes has one chain per session. ``share`` is a property of a
chain, computed from the fields, and is not in the JSON. The link of util weighs
100 ms, while its four commands (``rm``, ``ar``, ``ranlib``, ``touch``) add up
to 67 ms: 11 ms passed between each two of them:

    build: lower_bound_ms 201, span_ms 292, sum_ms 168 (share 0.69)
    |-- compile util.c      util  model_start_ms   0  weight_ms  26  sum_ms 26
    |-- link libutil.a      util  model_start_ms  26  weight_ms 100  sum_ms 67
    |     link libutil.a reads CMakeFiles/util.dir/util.c.o, written by compile util.c
    |-- custom version.h    app   model_start_ms 126  weight_ms   9  sum_ms  9
    |     app links util (CMakeLists.txt:9 target_link_libraries);
    |     custom command version.h is a command of app
    |-- compile main.c      app   model_start_ms 135  weight_ms  29  sum_ms 29
    |     compile main.c waits for custom command version.h, a command of its own target
    `-- link app            app   model_start_ms 164  weight_ms  37  sum_ms 37
          link app reads CMakeFiles/app.dir/main.c.o, written by compile main.c
    test: lower_bound_ms 256, span_ms 270, sum_ms 256 (share 0.95)
    `-- test app_runs       app   model_start_ms   0  weight_ms 256  sum_ms 256
    install: lower_bound_ms 4, span_ms 4, sum_ms 4 (share 1.0)
    `-- install             -     model_start_ms   0  weight_ms   4  sum_ms  4
    unattributed: none (core.custom gives version.h to app); unavailable: null

The build could not end before 201 ms with any number of cores; it took
292 ms. The other 91 ms are the gaps between the actions of the chain and the
time ``cmake --build`` spent before the first compile and after the last link.

The rules behind it:

* A wait never crosses sessions. Sessions run one after another, so a test
  that reads a program the build wrote is always satisfied by the session
  boundary, and a bound over both would include the gap between them.
* A link weighs its action's span, from its first command's start to its last
  command's end. ``sum_ms`` is the commands' durations added up; the two differ
  when commands of one action overlap or leave gaps.
* The edges are modeled and the measured times may overlap by a few
  milliseconds, so the bound can exceed the session's span by up to 2 ms per
  link.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from graphlib import TopologicalSorter

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason, TargetNode, action_span
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import Command, SessionKind

ID = "core.critical_path"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""

NO_TARGETS_REASON = (
    "no target graph: no configure of this tree was recorded, so most of what an action "
    "waits for is unknown; see the hints of core.summary"
)
NO_WORK_REASON = "no action ran in this run, so there is no chain"
NO_TIME_REASON = "the actions took no measurable time, so there is no chain"


@dataclass(frozen=True, kw_only=True)
class Link:
    """One action on a chain.

    Attributes:
        action: Id of the action.
        kind: What it was: compile, link, custom, test or install.
        target: Name of the target it belongs to, if any.
        name: What it is: a source path, the output files, or a test name.
        path: The file the link is about, to be shown in full; ``None`` for one
            that has none.
        weight_ms: Its span: first command's start to last command's end.
        sum_ms: Its commands' durations added up.
        model_start_ms: When it starts on the chain's own clock: the first link
            at 0, every other where the one before ends.
        start_ms: Measured start, epoch milliseconds.
        end_ms: Measured end, epoch milliseconds.
        waited: Why it waited for the link before it; ``None`` for the first link.
    """

    action: str
    kind: str
    target: str | None
    name: str
    path: RootedPath | None
    weight_ms: int
    sum_ms: int
    model_start_ms: int
    start_ms: int
    end_ms: int
    waited: Reason | None


@dataclass(frozen=True, kw_only=True)
class Chain:
    """The longest chain of one session.

    Attributes:
        session: Kind of the session.
        lower_bound_ms: Length of the chain: the least wall-clock time the
            session could take with unlimited parallelism.
        span_ms: The wall-clock span the session took, wrapper commands included.
        sum_ms: The commands of every link added up.
        links: The actions in order, each waiting for the one before.
    """

    session: SessionKind
    lower_bound_ms: int
    span_ms: int
    sum_ms: int
    links: tuple[Link, ...]

    @property
    def share(self) -> float:
        """Lower bound as a fraction of the span; 0 for a session with no span.

        Close to 1 means the session already ran at the speed its dependencies
        allow. Well below 1 means more parallelism would help, or that the
        session waited on something the model does not show.
        """
        return self.lower_bound_ms / self.span_ms if self.span_ms else 0.0


@dataclass(frozen=True, kw_only=True)
class Unattributed:
    """A custom command that belongs to no target.

    Attributes:
        action: Id of the action.
        name: Its outputs, or its command line when it has none.
        duration_ms: Its commands' durations added up.
    """

    action: str
    name: str
    duration_ms: int


@dataclass(frozen=True, kw_only=True)
class CriticalPathData:
    """The data of the ``core.critical_path`` section.

    Attributes:
        chains: One chain per session that ran actions, in pipeline order.
        unavailable: Why there are no chains, or ``None``.
        unattributed: Custom commands no target claims, longest first, at most
            ``--top``. They have no place in the target graph, so a wait of
            theirs may be missing from the chains.
    """

    chains: tuple[Chain, ...]
    unavailable: str | None
    unattributed: tuple[Unattributed, ...]


class CoreCriticalPath:
    """Plugin that writes the ``core.critical_path`` section.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action", "target", "belongs_to", "waited_for")
    writes: tuple[str, ...] = ("section:core.critical_path",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Find the longest wait chain of every session.

        Raises:
            graphlib.CycleError: The ``waited_for`` edges of a session form a cycle.
        """
        run = ctx.run
        commands = {c.id: c for c in run.commands}
        actions = [a for a in ctx.nodes("action") if isinstance(a, ActionNode)]
        targets = _target_names(ctx)
        chains: list[Chain] = []
        no_graph = False
        for session in run.sessions:
            own = {a.id: a for a in actions if a.session == session.kind}
            if not own:
                continue
            # Only a build waits on the target graph; tests and installs have their own edges.
            if session.kind == "build" and not run.targets.nodes:
                no_graph = True
                continue
            reasons = {
                (e.source, e.target): e.reason
                for e in ctx.edges("waited_for")
                if e.source in own and e.target in own
            }
            weights = {a.id: _span(a, commands) for a in own.values()}
            waits: dict[str, list[str]] = {}
            for waiter, waited in reasons:
                waits.setdefault(waiter, []).append(waited)
            finish, ids = longest_chain(weights, waits)
            if finish == 0:
                continue
            links = _links(ids, own, commands, targets, reasons)
            chains.append(
                Chain(
                    session=session.kind,
                    lower_bound_ms=finish,
                    span_ms=session.duration_ms,
                    sum_ms=sum(link.sum_ms for link in links),
                    links=links,
                )
            )
        ctx.set_section(
            CriticalPathData(
                chains=tuple(chains),
                unavailable=_unavailable(chains, has_actions=bool(actions), no_graph=no_graph),
                unattributed=_unattributed(actions, commands, targets, ctx.top),
            ),
            version=SECTION_VERSION,
        )
        return ()


def longest_chain(
    weights: Mapping[str, int], waits: Mapping[str, Sequence[str]]
) -> tuple[int, tuple[str, ...]]:
    """The heaviest chain of nodes that each wait for the one before.

    ``weights`` gives every node's weight; ``waits`` maps a node to the nodes it
    waited for. A chain finishes at the sum of its weights. Of equal chains the
    one that ends in the larger id wins, and so does the larger predecessor, so
    the answer does not depend on input order. An empty graph gives ``(0, ())``.

    Raises:
        graphlib.CycleError: The waits form a cycle.
        KeyError: A wait names a node that has no weight.
    """
    finish: dict[str, int] = {}
    previous: dict[str, str | None] = {}
    sorter = TopologicalSorter({node: waits.get(node, ()) for node in weights})
    for node in sorter.static_order():
        before = max(waits.get(node, ()), key=lambda other: (finish[other], other), default=None)
        previous[node] = before
        finish[node] = weights[node] + (finish[before] if before is not None else 0)
    if not finish:
        return 0, ()
    last = max(finish, key=lambda node: (finish[node], node))
    chain: list[str] = []
    cursor: str | None = last
    while cursor is not None:
        chain.append(cursor)
        cursor = previous[cursor]
    chain.reverse()
    return finish[last], tuple(chain)


def _span(action: ActionNode, commands: Mapping[str, Command]) -> int:
    """Length of an action from its first start to its last end."""
    start, end = action_span(action, commands)
    return end - start


def _links(
    ids: Sequence[str],
    actions: Mapping[str, ActionNode],
    commands: Mapping[str, Command],
    targets: Mapping[str, str],
    reasons: Mapping[tuple[str, str], Reason],
) -> tuple[Link, ...]:
    """Describe the chain's actions, each with the reason it waited for the one before."""
    links: list[Link] = []
    clock = 0
    for index, action_id in enumerate(ids):
        action = actions[action_id]
        start, end = action_span(action, commands)
        name, path = describe(action, commands)
        links.append(
            Link(
                action=action_id,
                kind=action.kind,
                target=targets.get(action_id),
                name=name,
                path=path,
                weight_ms=end - start,
                sum_ms=sum(commands[c].duration_ms for c in action.commands),
                model_start_ms=clock,
                start_ms=start,
                end_ms=end,
                waited=reasons[(action_id, ids[index - 1])] if index else None,
            )
        )
        clock += end - start
    return tuple(links)


def describe(action: ActionNode, commands: Mapping[str, Command]) -> tuple[str, RootedPath | None]:
    """What an action is called, and the file it is about (``core.timeline`` names too)."""
    if action.kind == "compile" and action.source is not None:
        return action.source.path, action.source
    if action.kind == "test":
        return action.test or action.id, None
    if action.outputs:
        return ", ".join(o.path for o in action.outputs), action.outputs[0]
    if action.kind == "custom":
        return commands[action.commands[0]].command_line or "(custom command)", None
    return action.kind, None


def _target_names(ctx: AnalyzeContext) -> dict[str, str]:
    """The target name of each action that belongs to one."""
    names = {t.id: t.name for t in ctx.run.targets.nodes}
    targets = {t.id: t for t in ctx.nodes("target") if isinstance(t, TargetNode)}
    found: dict[str, str] = {}
    for edge in ctx.edges("belongs_to"):
        target = targets.get(edge.target)
        if target is not None:
            found.setdefault(edge.source, names.get(target.target, target.target))
    return found


def _unattributed(
    actions: Sequence[ActionNode],
    commands: Mapping[str, Command],
    targets: Mapping[str, str],
    top: int,
) -> tuple[Unattributed, ...]:
    """Custom actions that belong to no target (not in ``targets``), longest first."""
    found = [
        Unattributed(
            action=a.id,
            name=describe(a, commands)[0],
            duration_ms=sum(commands[c].duration_ms for c in a.commands),
        )
        for a in actions
        if a.kind == "custom" and a.id not in targets
    ]
    found.sort(key=lambda u: (-u.duration_ms, u.action))
    return tuple(found[:top])


def _unavailable(chains: Sequence[Chain], *, has_actions: bool, no_graph: bool) -> str | None:
    """Why no chain could be found, if none was."""
    if chains:
        return None
    if not has_actions:
        return NO_WORK_REASON
    return NO_TARGETS_REASON if no_graph else NO_TIME_REASON


PLUGIN = CoreCriticalPath()
"""The core.critical_path plugin."""
