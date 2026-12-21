"""The ``core.summary`` plugin: totals, phases, the slowest items and what to fix first.

The summary answers the first questions about a run: how long each session
took, how much of that was work, where the time went by kind of command, and
which sources, targets and custom commands cost the most. It groups by what a
person thinks of as one thing. A static library takes several commands (``ar``
and ``ranlib`` among them), so a target's total adds up every command of every
action that belongs to it. Tests are left to ``core.tests``.

It also says when the run is missing something the other analyzers need, such
as a build recorded without its configure: ``hints`` holds those messages.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from longpole import __version__
from longpole.enriched import ActionNode, TargetNode
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import WRAPPER_ROLES, Command, Session, SessionKind

ID = "core.summary"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""

PHASE_ORDER: tuple[str, ...] = (
    "configure",
    "generate",
    "custom",
    "compile",
    "link",
    "install",
    "test",
)
"""Display order of the leaf roles; roles CMake adds later sort after these."""

NO_BUILD_HINT = (
    "No build was recorded in this store. A plain `ninja` or `make` run is stored only when "
    "the next `cmake` or `ctest` command fires a hook, so analyze after one. If the store is "
    "empty although you built after `longpole enable`, the callback could not run: `longpole` "
    "was probably not on the PATH of the process that ran CMake, and CMake then prints only "
    "'no such file or directory'. A tree configured before "
    "`longpole enable` records nothing until it is configured again: run cmake on it once. "
    "Visual Studio and Xcode generators record nothing. With the CMake module, the store is "
    "`.longpole` in the build directory; pass it with --store."
)

NO_CONFIGURE_HINT = (
    "This build has no configure: the configure of its key was not stored. Run cmake on the "
    "tree once more; the builds after that come with the target graph."
)


@dataclass(frozen=True, kw_only=True)
class SessionTotals:
    """Headline numbers of one session.

    Attributes:
        kind: Which stage of the pipeline the session records.
        capture: Id of the capture it came from.
        started_at: Start of its first command, UTC, ISO 8601.
        span_ms: Wall-clock time from the first command's start to the last
            command's end, wrapper commands included.
        busy_ms: Sum of the durations of the leaf commands; with perfect
            parallelism the span would approach ``busy_ms`` divided by the
            number of cores.
        command_count: Every command, wrappers included.
        failed_count: Leaf commands that exited with a non-zero status; a wrapper
            fails when what it encloses does, so it is not counted again.
        cmake_version: CMake that configured the tree, when known.
        generator: CMake generator of the tree, when known.
    """

    kind: SessionKind
    capture: str
    started_at: str
    span_ms: int
    busy_ms: int
    command_count: int
    failed_count: int
    cmake_version: str | None
    generator: str | None


@dataclass(frozen=True, kw_only=True)
class Phase:
    """Time spent in one kind of command.

    Attributes:
        role: The command role.
        count: Leaf commands of that role, in every session.
        total_ms: Their durations added up.
    """

    role: str
    count: int
    total_ms: int


@dataclass(frozen=True, kw_only=True)
class Entry:
    """One row of a slowest-items table.

    Attributes:
        name: What the row is about: a source path, a target or a custom
            command's outputs, in the spelling the run uses (relative to its root).
        path: The file the row is about, to be shown in full; ``None`` for
            a row that is not one file.
        total_ms: Durations of the grouped commands added up.
        count: How many commands were grouped.
        detail: A short note, such as ``1 compile, 1 link`` or ``failed (exit 1)``.
    """

    name: str
    path: RootedPath | None
    total_ms: int
    count: int
    detail: str


@dataclass(frozen=True, kw_only=True)
class SummaryData:
    """The data of the ``core.summary`` section.

    Attributes:
        sessions: Totals of each session, in pipeline order.
        phases: Time by command role over all sessions, in :data:`PHASE_ORDER`;
            only roles present.
        slowest_sources: Translation units by compile time, longest first.
        slowest_targets: Targets by the time of every command of their build actions.
        slowest_custom: Custom commands by duration, named by their outputs.
        hints: What is missing from the run and what to do about it.
    """

    sessions: tuple[SessionTotals, ...]
    phases: tuple[Phase, ...]
    slowest_sources: tuple[Entry, ...]
    slowest_targets: tuple[Entry, ...]
    slowest_custom: tuple[Entry, ...]
    hints: tuple[str, ...]


class CoreSummary:
    """Plugin that writes the ``core.summary`` section.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        requires: Ids of plugins that must have run first.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    requires: tuple[str, ...] = ("core.actions",)

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Add up the run's sessions, commands and actions."""
        run = ctx.run
        commands = {command.id: command for command in run.commands}
        actions = [a for a in ctx.nodes("action") if isinstance(a, ActionNode)]
        ctx.set_section(
            SummaryData(
                sessions=tuple(_totals(s, run.commands) for s in run.sessions),
                phases=_phases(c for c in run.commands if c.role not in WRAPPER_ROLES),
                slowest_sources=_slowest(
                    (a for a in actions if a.kind == "compile" and a.source is not None),
                    commands,
                    key=lambda a: a.source.path if a.source else "",
                    path=lambda a: a.source,
                    detail=_language_detail,
                    top=ctx.top,
                ),
                slowest_targets=_slowest_targets(ctx, actions, commands),
                slowest_custom=_slowest(
                    (a for a in actions if a.kind == "custom"),
                    commands,
                    key=lambda a: _custom_name(a, commands),
                    detail=_result_detail,
                    top=ctx.top,
                ),
                hints=_hints(run.sessions),
            ),
            version=SECTION_VERSION,
        )
        return ()


def _totals(session: Session, commands: Iterable[Command]) -> SessionTotals:
    """The headline numbers of one session; commands are matched to it by kind."""
    own = [command for command in commands if command.session == session.kind]
    return SessionTotals(
        kind=session.kind,
        capture=session.capture,
        started_at=datetime.fromtimestamp(session.start_ms / 1000, tz=UTC).isoformat(),
        span_ms=session.duration_ms,
        busy_ms=sum(c.duration_ms for c in own if c.role not in WRAPPER_ROLES),
        command_count=len(own),
        failed_count=sum(
            1 for c in own if c.role not in WRAPPER_ROLES and c.result not in (0, None)
        ),
        cmake_version=session.environment.cmake_version,
        generator=session.environment.generator,
    )


def _phases(leaves: Iterable[Command]) -> tuple[Phase, ...]:
    """Add up durations by role."""
    counts: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    for command in leaves:
        counts[command.role] += 1
        totals[command.role] += command.duration_ms
    return tuple(
        Phase(role=role, count=counts[role], total_ms=totals[role]) for role in _by_phase(counts)
    )


def _by_phase(roles: Iterable[str]) -> list[str]:
    """The roles present, known ones in display order, then the others by name."""
    present = set(roles)
    return [r for r in PHASE_ORDER if r in present] + sorted(present - set(PHASE_ORDER))


def _slowest_targets(
    ctx: AnalyzeContext, actions: list[ActionNode], commands: dict[str, Command]
) -> tuple[Entry, ...]:
    """Targets ranked by the commands of the build actions that belong to them."""
    names = {t.id: t.name for t in ctx.run.targets.nodes}
    by_id = {a.id: a for a in actions if a.kind != "test"}
    owned: dict[str, list[Command]] = {}
    for edge in ctx.edges("belongs_to"):
        action, node = by_id.get(edge.source), ctx.node(edge.target)
        if action is not None and isinstance(node, TargetNode):
            owned.setdefault(names.get(node.target, node.target), []).extend(
                commands[command_id] for command_id in action.commands
            )
    return _rank(owned, lambda _: None, _role_mix_detail, ctx.top)


def _slowest(
    actions: Iterable[ActionNode],
    commands: dict[str, Command],
    *,
    key: Callable[[ActionNode], str],
    detail: Callable[[list[Command]], str],
    top: int,
    path: Callable[[ActionNode], RootedPath | None] = lambda _: None,
) -> tuple[Entry, ...]:
    """Group the commands of actions by a name and rank the groups by total duration."""
    groups: dict[str, list[Command]] = {}
    paths: dict[str, RootedPath | None] = {}
    for action in actions:
        name = key(action)
        groups.setdefault(name, []).extend(commands[c] for c in action.commands)
        paths.setdefault(name, path(action))
    return _rank(groups, paths.get, detail, top)


def _rank(
    groups: dict[str, list[Command]],
    path: Callable[[str], RootedPath | None],
    detail: Callable[[list[Command]], str],
    top: int,
) -> tuple[Entry, ...]:
    """The ``top`` groups by total duration, longest first, ties by name."""
    entries = [
        Entry(
            name=name,
            path=path(name),
            total_ms=sum(c.duration_ms for c in members),
            count=len(members),
            detail=detail(members),
        )
        for name, members in groups.items()
    ]
    entries.sort(key=lambda entry: (-entry.total_ms, entry.name))
    return tuple(entries[:top])


def _language_detail(commands: list[Command]) -> str:
    """Languages of a group of compile commands."""
    return ", ".join(sorted({c.language for c in commands if c.language}))


def _role_mix_detail(commands: list[Command]) -> str:
    """What kinds of command a target's total is made of."""
    counts = Counter(c.role for c in commands)
    return ", ".join(f"{counts[role]} {role}" for role in _by_phase(counts))


def _result_detail(commands: list[Command]) -> str:
    """Whether a group of commands succeeded."""
    failures = [c.result for c in commands if c.result not in (0, None)]
    return f"failed (exit {failures[0]})" if failures else "passed"


def _custom_name(action: ActionNode, commands: dict[str, Command]) -> str:
    """Name a custom action by what it produces, else by its command line."""
    if action.outputs:
        return ", ".join(output.path for output in action.outputs)
    return commands[action.commands[0]].command_line or "(custom command)"


def _hints(sessions: tuple[Session, ...]) -> tuple[str, ...]:
    """The two setups that leave a run without what the analyzers need."""
    kinds = {session.kind for session in sessions}
    if not sessions:
        return (NO_BUILD_HINT,)
    if "configure" not in kinds:
        return (NO_CONFIGURE_HINT,)
    return ()


PLUGIN = CoreSummary()
"""The core.summary plugin."""
