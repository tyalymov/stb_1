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
from dataclasses import dataclass
from typing import TypeGuard

_TOTAL = "Total "
_SPLIT_OUT = {"ExecuteCompiler", "Frontend", "Backend", "Source"}
"""Totals that have a field of their own in ``TraceSummary``, so they are not phases."""


@dataclass(frozen=True, kw_only=True)
class Phase:
    """One kind of work the compiler did, such as ``InstantiateFunction``.

    Attributes:
        name: The event name without the ``Total `` prefix.
        us: Time of the outermost events with this name.
        count: How many events there were.
    """

    name: str
    us: int
    count: int


@dataclass(frozen=True, kw_only=True)
class Include:
    """One header, summed over every time the translation unit entered it.

    Attributes:
        path: The path as the compiler spelled it, normalized with ``os.path.normpath``.
        us: Inclusive time: the header and everything it includes. A header
            that includes itself is counted once for the outermost entry.
        self_us: ``us`` without the time of the headers it includes directly.
        count: How many times the header was entered.
    """

    path: str
    us: int
    self_us: int
    count: int


@dataclass(frozen=True, kw_only=True)
class TraceSummary:
    """What one compile spent its time on.

    A time is ``None`` when the trace has no ``Total`` event for it.

    Attributes:
        compiler_us: The whole compiler run (``Total ExecuteCompiler``).
        frontend_us: Parsing and semantic analysis (``Total Frontend``).
        backend_us: Optimization and code generation (``Total Backend``).
        headers_us: Clang's own total for includes (``Total Source``); it may
            leave out some of them, so it need not equal the sum of ``includes``.
        phases: All the other ``Total`` events, longest first.
        includes: Headers, most expensive (inclusive) first.
    """

    compiler_us: int | None
    frontend_us: int | None
    backend_us: int | None
    headers_us: int | None
    phases: tuple[Phase, ...]
    includes: tuple[Include, ...]


@dataclass(frozen=True, kw_only=True)
class _Interval:
    path: str
    start: int
    end: int


def summarize(doc: object) -> TraceSummary:
    """Summarize a parsed ``-ftime-trace`` document.

    Events that do not have the expected shape are skipped, and a ``b`` event
    that never gets its ``e`` is dropped.

    Raises:
        ValueError: ``doc`` is not an object with a ``traceEvents`` list.
    """
    if not isinstance(doc, dict) or not isinstance(events := doc.get("traceEvents"), list):  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        raise ValueError("not a -ftime-trace document: no traceEvents list")
    totals: dict[str, Phase] = {}
    intervals: list[_Interval] = []
    open_pairs: dict[tuple[object, object, object, object], list[tuple[str, int]]] = {}
    for event in events:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(event, dict):
            continue
        fields: dict[str, object] = event  # pyright: ignore[reportUnknownVariableType]
        name, phase = fields.get("name"), fields.get("ph")
        if not isinstance(name, str):
            continue
        if phase == "X" and name.startswith(_TOTAL):
            total = _total(name.removeprefix(_TOTAL), fields)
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
        includes=_includes(intervals),
    )


def _us(totals: dict[str, Phase], name: str) -> int | None:
    total = totals.get(name)
    return None if total is None else total.us


def _phases(totals: dict[str, Phase]) -> tuple[Phase, ...]:
    phases = [phase for name, phase in totals.items() if name not in _SPLIT_OUT]
    phases.sort(key=lambda phase: (-phase.us, phase.name))
    return tuple(phases)


def _finite(value: object) -> TypeGuard[int | float]:
    """Whether ``value`` is a number that ``int()`` can take; ``Infinity`` and ``1e999`` are not."""
    return isinstance(value, int | float) and math.isfinite(value)


def _total(name: str, fields: dict[str, object]) -> Phase | None:
    us = fields.get("dur")
    args = fields.get("args")
    count: object = None
    if isinstance(args, dict):
        fields_of_args: dict[str, object] = args  # pyright: ignore[reportUnknownVariableType]
        count = fields_of_args.get("count")
    if not _finite(us):
        return None
    return Phase(name=name, us=int(us), count=int(count) if _finite(count) else 0)


def _detail(fields: dict[str, object]) -> str | None:
    args = fields.get("args")
    detail = args.get("detail") if isinstance(args, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return detail if isinstance(detail, str) else None


def _read_source(
    fields: dict[str, object],
    phase: object,
    intervals: list[_Interval],
    open_pairs: dict[tuple[object, object, object, object], list[tuple[str, int]]],
) -> None:
    """Add the interval of one ``Source`` event, or finish an open ``b``/``e`` pair."""
    ts = fields.get("ts")
    if not _finite(ts):
        return
    if phase == "X":
        dur, detail = fields.get("dur"), _detail(fields)
        if _finite(dur) and _finite(ts + dur) and detail is not None and not detail.startswith("<"):
            intervals.append(_Interval(path=detail, start=int(ts), end=int(ts + dur)))
        return
    # Async events are matched per track; pairs from one thread may nest or follow each other.
    key = (fields.get("pid"), fields.get("tid"), fields.get("cat"), fields.get("id"))
    if phase == "b":
        # A ``<...>`` detail is still pushed, so that its ``e`` does not pop a real header.
        open_pairs.setdefault(key, []).append((_detail(fields) or "<unknown>", int(ts)))
    elif phase == "e" and (stack := open_pairs.get(key)):
        path, start = stack.pop()
        if not path.startswith("<"):
            intervals.append(_Interval(path=path, start=start, end=int(ts)))


def _includes(intervals: list[_Interval]) -> tuple[Include, ...]:
    """Sum the intervals per header; self time is the length minus the direct children.

    Inclusive time is added only for an interval that has no open ancestor with
    the same path, so a header that includes itself is not counted per nesting.
    """
    # Parents come before the children they contain. The longer interval comes first on a tie;
    # for equal intervals the later one in the input comes first, because Clang writes the
    # inner include before the outer one.
    order = sorted(
        range(len(intervals)),
        key=lambda index: (intervals[index].start, -intervals[index].end, -index),
    )
    ordered = [intervals[index] for index in order]
    paths = [os.path.normpath(interval.path) for interval in ordered]
    child_us = [0] * len(ordered)
    nested = [False] * len(ordered)  # an open ancestor has the same path
    parents: list[int] = []
    for index, interval in enumerate(ordered):
        while parents and ordered[parents[-1]].end <= interval.start:
            parents.pop()
        if parents and interval.end <= ordered[parents[-1]].end:
            child_us[parents[-1]] += interval.end - interval.start
        nested[index] = any(paths[parent] == paths[index] for parent in parents)
        parents.append(index)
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
