"""Summarize one ``-ftime-trace`` document.

Pure: it takes the parsed JSON and returns numbers, with no files and no graph.
All times are integer microseconds, as in the trace.

Facts about the documents, checked on Clang 21 output:

- A ``Total <name>`` event holds the time of the outermost events with that
  name, so recursion is not counted twice. ``Total Source`` is Clang's own
  total for includes; it leaves some of them out, so it need not match the
  sum over the ``Source`` events.
- ``Source`` events are the include tree. Clang 21 writes them as async pairs
  (``ph`` ``b`` and ``e``), each pair next to the other and in completion
  order, so the file is not sorted by time. Older Clang versions wrote ``X``
  events. Both forms are read.
- Details like ``<command line>`` and ``<built-in>`` are not files.
- Events shorter than ``-ftime-trace-granularity`` (500 us by default) are
  not written, and the trace does not say which granularity was used.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeGuard


@dataclass(frozen=True, kw_only=True)
class Phase:
    """One kind of work the compiler did, such as ``InstantiateFunction``."""

    # The event name without the ``Total `` prefix.
    name: str
    us: int
    count: int


@dataclass(frozen=True, kw_only=True)
class Include:
    """One header, summed over every time the translation unit entered it."""

    # What ``normalize`` made of the compiler's spelling.
    path: str
    # Inclusive: the header and everything it includes. A header that includes itself
    # is counted once for the outermost entry.
    us: int
    # ``us`` without the time of the headers it includes directly.
    self_us: int
    count: int


@dataclass(frozen=True, kw_only=True)
class TraceSummary:
    """What one compile spent its time on.

    A time is ``None`` when the trace has no ``Total`` event for it.
    """

    # ``Total ExecuteCompiler``.
    compiler_us: int | None
    # ``Total Frontend``: parsing and semantic analysis.
    frontend_us: int | None
    # ``Total Backend``: optimization and code generation.
    backend_us: int | None
    # ``Total Source``, Clang's own total for includes. It may leave out some of them,
    # so it need not equal the sum of ``includes``.
    headers_us: int | None
    # All the other ``Total`` events, longest first.
    phases: tuple[Phase, ...]
    # The most expensive (inclusive) first.
    includes: tuple[Include, ...]


@dataclass(frozen=True, kw_only=True)
class _Interval:
    path: str
    start: int
    end: int
    # ``pid`` and ``tid``: an interval nests only in one of the same thread.
    thread: tuple[object, object]


def summarize(doc: object, normalize: Callable[[str], str] = os.path.normpath) -> TraceSummary:
    """Skip events of an unexpected shape, and drop a ``b`` event that never gets its ``e``."""
    if not isinstance(doc, dict) or not isinstance(events := doc.get("traceEvents"), list):  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        raise ValueError("not a -ftime-trace document: no traceEvents list")
    totals: dict[str, Phase] = {}
    intervals: list[_Interval] = []
    open_pairs: dict[tuple[object, object, object, object], list[tuple[str, int | None]]] = {}
    for event in events:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(event, dict):
            continue
        fields: dict[str, object] = event  # pyright: ignore[reportUnknownVariableType]
        name, phase = fields.get("name"), fields.get("ph")
        if not isinstance(name, str):
            continue
        if phase == "X" and name.startswith("Total "):
            total = _total(name.removeprefix("Total "), fields)
            if total is not None:
                totals[total.name] = total
        elif name == "Source":
            _read_source(fields, phase, intervals, open_pairs)
    return TraceSummary(
        compiler_us=_us(totals, "ExecuteCompiler"),
        frontend_us=_us(totals, "Frontend"),
        backend_us=_us(totals, "Backend"),
        headers_us=_us(totals, "Source"),
        phases=_phases(totals),
        includes=_includes(intervals, normalize),
    )


def _us(totals: dict[str, Phase], name: str) -> int | None:
    total = totals.get(name)
    return None if total is None else total.us


def _phases(totals: dict[str, Phase]) -> tuple[Phase, ...]:
    # The totals left out have a field of their own in TraceSummary.
    phases = [
        phase
        for name, phase in totals.items()
        if name not in {"ExecuteCompiler", "Frontend", "Backend", "Source"}
    ]
    phases.sort(key=lambda phase: (-phase.us, phase.name))
    return tuple(phases)


def _finite(value: object) -> TypeGuard[int | float]:
    """``Infinity``, ``1e999`` and ``true`` are not numbers to count with."""
    return not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(value)


def _total(name: str, fields: dict[str, object]) -> Phase | None:
    us = fields.get("dur")
    args = fields.get("args")
    count: object = None
    if isinstance(args, dict):
        fields_of_args: dict[str, object] = args  # pyright: ignore[reportUnknownVariableType]
        count = fields_of_args.get("count")
    if not _finite(us) or us < 0:
        return None
    return Phase(name=name, us=int(us), count=int(count) if _finite(count) and count >= 0 else 0)


def _detail(fields: dict[str, object]) -> str | None:
    args = fields.get("args")
    detail = args.get("detail") if isinstance(args, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(detail, str):
        return None
    try:
        detail.encode()  # SQLite cannot store an unpaired surrogate, which JSON can escape
    except UnicodeEncodeError:
        return None
    return detail


def _read_source(
    fields: dict[str, object],
    phase: object,
    intervals: list[_Interval],
    open_pairs: dict[tuple[object, object, object, object], list[tuple[str, int | None]]],
) -> None:
    """Add the interval of one ``Source`` event, or finish an open ``b``/``e`` pair."""
    ts = fields.get("ts")
    thread = (fields.get("pid"), fields.get("tid"))
    # Async events are matched per track; pairs from one thread may nest or follow each other.
    key = (*thread, fields.get("cat"), fields.get("id"))
    # A list or an object cannot be part of a dictionary key.
    if any(isinstance(part, list | dict) for part in key):
        return
    time = int(ts) if _finite(ts) else None
    if phase == "X":
        dur, detail = fields.get("dur"), _detail(fields)
        if (
            time is not None
            and _finite(dur)
            and dur >= 0
            and detail is not None
            and not detail.startswith("<")
        ):
            intervals.append(_Interval(path=detail, start=time, end=time + int(dur), thread=thread))
        return
    if phase == "b":
        # Pushed even with no usable detail or time, so that its ``e`` does not pop another header.
        open_pairs.setdefault(key, []).append((_detail(fields) or "<unknown>", time))
    elif phase == "e" and (stack := open_pairs.get(key)):
        path, start = stack.pop()
        if not path.startswith("<") and start is not None and time is not None and time >= start:
            intervals.append(_Interval(path=path, start=start, end=time, thread=thread))


def _includes(intervals: list[_Interval], normalize: Callable[[str], str]) -> tuple[Include, ...]:
    """Sum the intervals per header; self time is the length minus the direct children.

    Inclusive time is added only for an interval that no interval with the same path
    contains, so a header that includes itself is not counted per nesting.
    """
    # Parents come before the children they contain. The longer interval comes first on a tie;
    # for equal intervals the later one in the input comes first, because Clang writes the
    # inner include before the outer one.
    order = sorted(
        range(len(intervals)),
        key=lambda index: (intervals[index].start, -intervals[index].end, -index),
    )
    ordered = [intervals[index] for index in order]
    paths = [normalize(interval.path) for interval in ordered]
    child_us = [0] * len(ordered)
    nested = [False] * len(ordered)  # a containing interval has the same path
    open_by_thread: dict[tuple[object, object], list[int]] = {}
    for index, interval in enumerate(ordered):
        still_open = [
            other
            for other in open_by_thread.get(interval.thread, [])
            if ordered[other].end > interval.start
        ]
        parents = [other for other in still_open if interval.end <= ordered[other].end]
        if parents:
            child_us[parents[-1]] += interval.end - interval.start
        nested[index] = any(paths[parent] == paths[index] for parent in parents)
        open_by_thread[interval.thread] = [*still_open, index]
    sums: dict[str, tuple[int, int, int]] = {}
    for index, interval in enumerate(ordered):
        length = interval.end - interval.start
        us, self_us, count = sums.get(paths[index], (0, 0, 0))
        sums[paths[index]] = (
            us + (0 if nested[index] else length),
            self_us + max(length - child_us[index], 0),
            count + 1,
        )
    includes = [Include(path=path, us=us, self_us=s, count=n) for path, (us, s, n) in sums.items()]
    includes.sort(key=lambda include: (-include.us, include.path))
    return tuple(includes)
