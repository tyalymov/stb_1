"""The ``core.perfetto`` plugin: the timeline as a Perfetto trace, in the Chrome JSON format.

Perfetto (https://ui.perfetto.dev) opens JSON trace files directly, so this is
the cheapest way to look at a build on a timeline. ``longpole export --perfetto
PATH`` writes the trace. The plugin reads the ``core.timeline`` section and,
when the report has it, the ``core.critical_path`` section; it never reads the
graph.

Example: the project of :mod:`longpole.core.graph`, built with clang,
then analyzed and written with:

    longpole analyze --store store --plugins clang
    longpole export --store store --perfetto trace.json

The ``core.timeline`` section holds every command of every session, the actions
made of them and the waits between actions. A part of the build session
(``@6890...`` is the File API id of the ``src`` directory, shortened):

    "targets": ["app", "util"]
    command  build:6  custom   7 ms  cmake -E copy .../version.h.in version.h
    command  build:7  compile 35 ms  clang ... -c /tmp/lp-demo2/src/main.c
    action   custom:build:version.h                  target app, commands build:6
    action   compile:app::@6890...:source:main.c     target app, commands build:7
    wait     compile:app::@6890...:source:main.c  --waits for-->  custom:build:version.h
             "compile main.c waits for custom command version.h, a command of its own target"

The plugin writes a trace of 63 events. Drawn as Perfetto shows it, with each
slice as its start and length in ms from the first command:

    cmake (pid 0)
    |-- configure     configure 0+1613
    |-- generate      generate 1619+387
    |-- cmakeBuild    cmakeBuild 2144+950
    |-- cmakeInstall  cmakeInstall 3577+4
    `-- ctest         ctest 3210+250
    critical path (pid 1)
    |-- util compile     2162+20
    |-- util link        2195+784
    |-- app custom       2991+7
    |-- app compile      3008+35
    |-- app link         3057+32
    |-- app test         3218+229
    `-- install install  3577+4
    tests (pid 2)                            (empty: the one test belongs to app)
    custom commands outside targets (pid 3)  (empty)
    app (pid 10)
    |-- custom   version.h 2991+7
    |-- compile  main.c 3008+35
    |-- link     app 3057+32
    `-- test     app_runs 3218+229
    util (pid 11)
    |-- compile  util.c 2162+20
    `-- link     libutil.a 2195+7, 2211+377, 2597+365, 2972+7

and six flow arrows, one per wait, each named after its reason. The wait above
becomes an arrow from the end of ``version.h`` to the start of ``main.c``:

    start   {"name": "compile main.c waits for custom command version.h, a command of its
            own target", "cat": "dependency", "id": 1, "ph": "s", "ts": 2997999, "pid": 10,
            "tid": 1}
    finish  {"name": <the same>, "cat": "dependency", "id": 1, "ph": "f", "bp": "e",
            "ts": 3008000, "pid": 10, "tid": 2}

The slice of ``main.c`` carries the command in ``args``:

    slice   {"name": "main.c", "cat": "compile", "ph": "X", "ts": 3008000, "dur": 35000,
            "pid": 10, "tid": 2, "args": {"role": "compile", "result": 0,
            "argv": ["/usr/bin/clang", ...], "outputs": [".../CMakeFiles/app.dir/main.c.o"],
            "output_sizes": [856], "action": "compile:app::@6890...:source:main.c",
            "target": "app"}}

The rules behind it:

* Each target is a process, from pid 10 in the order of ``targets``. Four fixed
  processes come first: ``cmake`` for the wrappers and other commands of no target,
  ``critical path``, ``tests`` for tests of no target, and custom commands outside
  targets. They are named even when empty.
* Each role of command is a thread of its process. Commands that overlap in time
  go on separate lanes of the same role, named ``compile #2`` and so on, because
  a thread in this format is a stack: a slice must nest inside or sit beside its
  neighbours, never straddle them.
* A slice is named the way a person looks for it: a compile by its source file,
  a test by its name, anything else by its first output, or by its role.
* Every wait whose two actions have commands becomes a flow arrow from the last
  command of the action waited for to the first command of the waiter. A wait may
  cross sessions, as ``test app_runs`` waits for ``link app``. The arrow starts
  1 us before its slice ends, since at the very end it binds to nothing.
* The critical path process has one lane per link of every chain, at the time the
  action really ran: links of one chain overlap in real time.
* Times are microseconds from the earliest command, so the trace begins at zero;
  ``otherData`` keeps the build, its key, CMake's version and generator and the
  start of each session.
* Without ``core.timeline``, or with one in a version or shape this plugin does
  not know, the plugin fails: a trace cannot be drawn from a guess. A
  ``core.critical_path`` in a version it does not know leaves the critical path
  process empty, with a warning; one whose data does not fit its shape fails the
  plugin.

The format is documented at
https://docs.google.com/document/d/1CvAClvFfyA5R-PhYUmn5OOQtYMH4h6I0nSsKchNAySU.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final, TypeVar, cast

from longpole import __version__
from longpole.core.analysis import critical_path as core_critical_path
from longpole.core.analysis import timeline as core_timeline
from longpole.errors import PluginError
from longpole.jsonfields import FieldError, load_dataclass
from longpole.model import BuildHeader
from longpole.plugins.api import PLUGIN_API_VERSION, ExportContext

ID = "core.perfetto"

CMAKE_PID: Final = 0
"""Process of the commands CMake itself runs: configure, generate and the wrappers."""
CRITICAL_PATH_PID: Final = 1
TESTS_PID: Final = 2
UNATTRIBUTED_PID: Final = 3
FIRST_TARGET_PID: Final = 10

CRITICAL_PATH_CATEGORY: Final = "critical-path"
DEPENDENCY_CATEGORY: Final = "dependency"

_ROLE_ORDER: Final = ("configure", "generate", "custom", "compile", "link", "install", "test")

Event = dict[str, object]

_T = TypeVar("_T")


@dataclass(frozen=True, kw_only=True)
class _Placed:
    """Where a command landed in the trace.

    Attributes:
        command: The command.
        action: The action it belongs to, or ``None`` for a wrapper.
        pid: Its process.
        tid: Its thread, one per role and lane of its process.
        lane: Its lane among those of its role.
    """

    command: core_timeline.TimedCommand
    action: core_timeline.TimedAction | None
    pid: int
    tid: int
    lane: int


class CorePerfetto:
    """Plugin that writes the ``perfetto`` document.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
        formats: The formats this plugin draws.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    formats: tuple[str, ...] = ("perfetto",)

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        """Write the trace; do nothing for other formats.

        Raises:
            PluginError: ``core.timeline`` is missing, or in a version or shape this
                plugin does not know.
        """
        if ctx.format != "perfetto":
            return ()
        timeline = _load(
            ctx, core_timeline.ID, core_timeline.SECTION_VERSION, core_timeline.TimelineData
        )
        if timeline is None:
            raise PluginError(f"the report has no {core_timeline.ID} section in a known version")
        warnings: list[str] = []
        path = None
        if ctx.section(core_critical_path.ID) is not None:
            path = _load(
                ctx,
                core_critical_path.ID,
                core_critical_path.SECTION_VERSION,
                core_critical_path.CriticalPathData,
            )
            if path is None:
                warnings.append(
                    f"{core_critical_path.ID} is in a version this plugin does not know; "
                    "the trace has no critical path"
                )
        ctx.write(json.dumps(_document(ctx.report.header, timeline, path), separators=(",", ":")))
        return tuple(warnings)


def _load(ctx: ExportContext, section_id: str, version: int, cls: type[_T]) -> _T | None:
    """The data of a section in the version this plugin knows, or ``None`` if there is none.

    Raises:
        PluginError: The data does not fit the section's shape.
    """
    section = ctx.section(section_id)
    if section is None or section.version != version:
        return None
    try:
        return load_dataclass(cls, section.data)
    except FieldError as exc:
        raise PluginError(f"{section_id} does not fit its format: {exc}") from exc


def _document(
    header: BuildHeader,
    timeline: core_timeline.TimelineData,
    path: core_critical_path.CriticalPathData | None,
) -> dict[str, object]:
    """Build the trace document.

    Timestamps are microseconds from the earliest command start, so the trace
    begins at zero.
    """
    commands = [c for s in timeline.sessions for c in s.commands]
    origin_ms = min((c.start_ms for c in commands), default=0)
    pids = {name: FIRST_TARGET_PID + i for i, name in enumerate(timeline.targets)}
    placed = _place(timeline, pids)
    events: list[Event] = []
    events.extend(_process_metadata(pids))
    events.extend(_thread_metadata(placed))
    events.extend(_command_event(header, item, origin_ms) for item in placed)
    events.extend(_flow_events(timeline, placed, origin_ms))
    if path is not None:
        events.extend(_critical_path_events(path, origin_ms))
    return {
        "traceEvents": events,
        "displayTimeUnit": "ms",
        "otherData": {
            "longpole": __version__,
            "build": header.build,
            "key": header.key,
            "labels": list(header.labels),
            "tool_version": header.tool_version,
            "build_dir": header.build_dir,
            "source_dir": header.source_dir,
            "cmake_version": header.tree.cmake_version if header.tree is not None else None,
            "generator": header.tree.generator if header.tree is not None else None,
            "sessions": [{"kind": s.kind, "start_ms": s.start_ms} for s in timeline.sessions],
        },
    }


def _pid_of(
    command: core_timeline.TimedCommand,
    action: core_timeline.TimedAction | None,
    pids: Mapping[str, int],
) -> int:
    """Pick the process a command belongs to."""
    if action is not None and action.target in pids:
        return pids[cast("str", action.target)]
    kind = action.kind if action is not None else command.role
    if kind == "test":
        return TESTS_PID
    if kind == "custom":
        return UNATTRIBUTED_PID
    return CMAKE_PID


def _place(timeline: core_timeline.TimelineData, pids: Mapping[str, int]) -> list[_Placed]:
    """Give every command a process and a lane within it.

    Lanes are allocated per process and role: a command takes the first lane
    whose previous occupant finished before it started, so commands on one
    lane never overlap and Perfetto draws them as flat slices.
    """
    owners = {
        (s.kind, command_id): action
        for s in timeline.sessions
        for action in s.actions
        for command_id in action.commands
    }
    entries = [
        (command, owners.get((s.kind, command.id)))
        for s in timeline.sessions
        for command in s.commands
    ]
    entries.sort(key=lambda e: (e[0].start_ms, -e[0].duration_ms, e[0].id))
    lane_ends: dict[tuple[int, str], list[int]] = {}
    found: list[tuple[core_timeline.TimedCommand, core_timeline.TimedAction | None, int, int]] = []
    for command, action in entries:
        pid = _pid_of(command, action, pids)
        lanes = lane_ends.setdefault((pid, command.role), [])
        end = command.start_ms + command.duration_ms
        for lane, busy_until in enumerate(lanes):
            if busy_until <= command.start_ms:
                lanes[lane] = end
                break
        else:
            lane = len(lanes)
            lanes.append(end)
        found.append((command, action, pid, lane))
    tids = _tids({(pid, command.role, lane) for command, _, pid, lane in found})
    return [
        _Placed(
            command=command, action=action, pid=pid, tid=tids[(pid, command.role, lane)], lane=lane
        )
        for command, action, pid, lane in found
    ]


def _tids(lanes: set[tuple[int, str, int]]) -> dict[tuple[int, str, int], int]:
    """Number the threads of each process from 1, lanes of one role together.

    A counter per process, not arithmetic on the role, so two lanes never share a number.
    """

    def order(key: tuple[int, str, int]) -> tuple[int, int, int, str]:
        pid, role, lane = key
        return (
            pid,
            _ROLE_ORDER.index(role) if role in _ROLE_ORDER else len(_ROLE_ORDER),
            lane,
            role,
        )

    tids: dict[tuple[int, str, int], int] = {}
    next_tid: dict[int, int] = {}
    for key in sorted(lanes, key=order):
        next_tid[key[0]] = next_tid.get(key[0], 0) + 1
        tids[key] = next_tid[key[0]]
    return tids


def _process_metadata(pids: Mapping[str, int]) -> Iterable[Event]:
    """Name and order the processes.

    Yields:
        ``process_name`` and ``process_sort_index`` metadata events.
    """
    fixed = {
        CMAKE_PID: "cmake",
        CRITICAL_PATH_PID: "critical path",
        TESTS_PID: "tests",
        UNATTRIBUTED_PID: "custom commands outside targets",
    }
    for pid, name in [*fixed.items(), *((pid, name) for name, pid in pids.items())]:
        yield _metadata("process_name", pid, 0, {"name": name})
        yield _metadata("process_sort_index", pid, 0, {"sort_index": pid})


def _thread_metadata(placed: list[_Placed]) -> Iterable[Event]:
    """Name every lane after its role.

    Yields:
        One ``thread_name`` event per distinct lane.
    """
    seen: set[tuple[int, int]] = set()
    for item in placed:
        key = (item.pid, item.tid)
        if key in seen:
            continue
        seen.add(key)
        role = item.command.role
        name = role if item.lane == 0 else f"{role} #{item.lane + 1}"
        yield _metadata("thread_name", item.pid, item.tid, {"name": name})


def _metadata(kind: str, pid: int, tid: int, args: dict[str, object]) -> Event:
    """A metadata event."""
    return {"ph": "M", "name": kind, "pid": pid, "tid": tid, "args": args}


def _command_event(header: BuildHeader, item: _Placed, origin_ms: int) -> Event:
    """A complete event for one command."""
    command, action = item.command, item.action
    args: dict[str, object] = {"role": command.role, "result": command.result}
    if command.argv is not None:
        args["argv"] = list(command.argv)
    if command.outputs:
        args["outputs"] = [header.absolute(o.path) for o in command.outputs]
        args["output_sizes"] = [o.size for o in command.outputs]
    if command.metrics is not None:
        args["max_rss_kib"] = command.metrics.max_rss_kib
        args["user_time_us"] = command.metrics.user_time_us
        args["system_time_us"] = command.metrics.system_time_us
    if action is not None:
        args["action"] = action.id
        if action.target is not None:
            args["target"] = action.target
    return {
        "name": _name(command, action),
        "cat": command.role,
        "ph": "X",
        "ts": (command.start_ms - origin_ms) * 1000,
        "dur": command.duration_ms * 1000,
        "pid": item.pid,
        "tid": item.tid,
        "args": args,
    }


def _name(command: core_timeline.TimedCommand, action: core_timeline.TimedAction | None) -> str:
    """Label a command the way a person looks for it."""
    if action is not None and action.kind == "compile":
        return action.name.rsplit("/", 1)[-1]
    if action is not None and action.kind == "test":
        return action.name
    if command.outputs:
        return command.outputs[0].path.path
    return command.role


def _flow_events(
    timeline: core_timeline.TimelineData, placed: list[_Placed], origin_ms: int
) -> Iterable[Event]:
    """Draw an arrow from the last command of the action waited for to the first of the waiter.

    The arrow is named after the reason. A wait may cross sessions, so the
    waited action is looked up in all of them.

    Yields:
        Paired flow start and finish events for every wait whose two actions
        have commands.
    """
    by_action: dict[str, list[_Placed]] = {}
    for item in placed:
        if item.action is not None:
            by_action.setdefault(item.action.id, []).append(item)
    flow_id = 0
    for session in timeline.sessions:
        for wait in session.waits:
            waiter = by_action.get(wait.waiter)
            waited = by_action.get(wait.waited)
            if not waiter or not waited:
                continue
            flow_id += 1
            last = max(waited, key=lambda i: i.command.start_ms + i.command.duration_ms)
            first = min(waiter, key=lambda i: i.command.start_ms)
            common: Event = {"name": wait.reason, "cat": DEPENDENCY_CATEGORY, "id": flow_id}
            yield {
                **common,
                "ph": "s",
                "ts": _flow_start(last.command, origin_ms),
                "pid": last.pid,
                "tid": last.tid,
            }
            yield {
                **common,
                "ph": "f",
                "bp": "e",
                "ts": (first.command.start_ms - origin_ms) * 1000,
                "pid": first.pid,
                "tid": first.tid,
            }


def _flow_start(command: core_timeline.TimedCommand, origin_ms: int) -> int:
    """Start of a flow in microseconds, 1 before the slice ends: at the end it binds to nothing."""
    start = (command.start_ms - origin_ms) * 1000
    return max(start, start + command.duration_ms * 1000 - 1)


def _critical_path_events(
    path: core_critical_path.CriticalPathData, origin_ms: int
) -> Iterable[Event]:
    """One slice per link of every chain, at the time its action actually ran.

    The links of a chain overlap in real time, since the build runs dependents
    alongside their dependencies, so each one gets a lane of its own and the
    lane is named after it.

    Yields:
        Thread metadata and complete events on the critical path process.
    """
    links = [link for chain in path.chains for link in chain.links]
    for lane, link in enumerate(links, start=1):
        label = f"{link.target or link.name} {link.kind}"
        args: dict[str, object] = {
            "name": link.name,
            "weight_ms": link.weight_ms,
            "sum_ms": link.sum_ms,
            "model_start_ms": link.model_start_ms,
        }
        if link.waited is not None:
            args["waited"] = link.waited.text
        yield _metadata("thread_name", CRITICAL_PATH_PID, lane, {"name": label})
        yield {
            "name": label,
            "cat": CRITICAL_PATH_CATEGORY,
            "ph": "X",
            "ts": (link.start_ms - origin_ms) * 1000,
            "dur": (link.end_ms - link.start_ms) * 1000,
            "pid": CRITICAL_PATH_PID,
            "tid": lane,
            "args": args,
        }


PLUGIN = CorePerfetto()
"""The core.perfetto plugin."""
