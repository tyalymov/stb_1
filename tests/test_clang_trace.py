"""The ``-ftime-trace`` summary: includes, self time and totals, on hand-written documents."""

from __future__ import annotations

from typing import Any

import pytest

from longpole.plugins.clang.trace import Include, Phase, summarize
from tests.support.clang import pair, total


def doc(*events: object) -> dict[str, object]:
    """A trace document with these events."""
    return {"traceEvents": list(events), "beginningOfTime": 1}


def complete(path: str, start: int, dur: int) -> dict[str, object]:
    """A ``Source`` complete event, as older Clang versions write an include."""
    return {
        "pid": 1, "tid": 1, "ph": "X", "ts": start, "dur": dur, "name": "Source",
        "args": {"detail": path},
    }  # fmt: skip


def test_nested_pairs_in_completion_order_give_inclusive_and_self_time() -> None:
    """The inner header is written before the outer one; the outer one holds it."""
    events = [*pair("/inc/inner.h", 20, 50), *pair("/inc/outer.h", 10, 100)]
    summary = summarize(doc(*events))
    assert summary.includes == (
        Include(path="/inc/outer.h", us=90, self_us=60, count=1),
        Include(path="/inc/inner.h", us=30, self_us=30, count=1),
    )


def test_self_time_takes_only_direct_children_off() -> None:
    """A grandchild is inside the child, so it is taken off once, with the child."""
    events = [*pair("c.h", 30, 40), *pair("b.h", 20, 60), *pair("a.h", 10, 100)]
    by_path = {i.path: i for i in summarize(doc(*events)).includes}
    assert (by_path["a.h"].us, by_path["a.h"].self_us) == (90, 50)
    assert (by_path["b.h"].us, by_path["b.h"].self_us) == (40, 30)
    assert (by_path["c.h"].us, by_path["c.h"].self_us) == (10, 10)


def test_nested_order_of_begin_and_end_events_matches_through_the_stack() -> None:
    """``b b e e`` works as well as ``b e b e``."""
    outer, inner = pair("outer.h", 0, 100), pair("inner.h", 10, 30)
    events = [outer[0], inner[0], inner[1], outer[1]]
    by_path = {i.path: i for i in summarize(doc(*events)).includes}
    assert (by_path["outer.h"].us, by_path["outer.h"].self_us) == (100, 80)
    assert (by_path["inner.h"].us, by_path["inner.h"].self_us) == (20, 20)


def test_pairs_of_different_threads_do_not_mix() -> None:
    """Two threads that use the same ``id`` are two tracks, and neither nests in the other."""
    first, second = pair("a.h", 0, 100, tid=1), pair("b.h", 10, 30, tid=2)
    events = [first[0], second[0], first[1], second[1], *pair("a.h", 40, 60, tid=2)]
    assert summarize(doc(*events)).includes == (
        Include(path="a.h", us=120, self_us=120, count=2),
        Include(path="b.h", us=20, self_us=20, count=1),
    )


def test_x_events_are_read_as_the_older_form() -> None:
    """Older Clang versions wrote ``Source`` as complete events."""
    events = [complete("o.h", 10, 90), complete("i.h", 20, 30)]
    assert summarize(doc(*events)).includes == (
        Include(path="o.h", us=90, self_us=60, count=1),
        Include(path="i.h", us=30, self_us=30, count=1),
    )


def test_partly_overlapping_intervals_do_not_contain_each_other() -> None:
    events = [
        complete("a.h", 0, 50),
        complete("b.h", 30, 50),
        complete("a.h", 60, 10),
        complete("b.h", 75, 20),
    ]
    assert summarize(doc(*events)).includes == (
        Include(path="b.h", us=70, self_us=60, count=2),
        Include(path="a.h", us=60, self_us=60, count=2),
    )


@pytest.mark.parametrize(("start", "end"), [(True, 30), (10, True)])
def test_a_pair_with_a_bad_timestamp_leaves_the_outer_pair_whole(start: Any, end: Any) -> None:
    outer, inner = pair("outer.h", 0, 100), pair("inner.h", start, end)
    events = [outer[0], *inner, outer[1]]
    assert summarize(doc(*events)).includes == (
        Include(path="outer.h", us=100, self_us=100, count=1),
    )


def test_details_in_angle_brackets_are_not_headers() -> None:
    """``<command line>`` and ``<built-in>`` have no file; skipping them leaves the others alone."""
    events = [
        *pair("<command line>", 0, 2),
        *pair("<built-in>", 3, 8),
        *pair("real.h", 10, 20),
    ]
    assert [i.path for i in summarize(doc(*events)).includes] == ["real.h"]


def test_a_header_entered_twice_is_summed() -> None:
    """Two entries of one header add up, with the count."""
    events = [*pair("h.h", 0, 10), *pair("h.h", 20, 50)]
    assert summarize(doc(*events)).includes == (Include(path="h.h", us=40, self_us=40, count=2),)


def test_paths_are_normalized() -> None:
    """Two spellings of one header are one header."""
    events = [*pair("/a/b/../h.h", 0, 10), *pair("/a/./h.h", 20, 30)]
    assert summarize(doc(*events)).includes == (Include(path="/a/h.h", us=20, self_us=20, count=2),)


def test_an_unmatched_begin_or_end_is_ignored() -> None:
    """A trace cut short leaves a ``b`` without an ``e``; the other headers are still read."""
    events = [pair("lost.h", 0, 1)[1], *pair("ok.h", 10, 20), pair("cut.h", 30, 40)[0]]
    assert [i.path for i in summarize(doc(*events)).includes] == ["ok.h"]


def test_totals_fill_the_named_fields_and_the_rest_are_phases() -> None:
    """The four named totals are fields, the others are phases, longest first."""
    summary = summarize(
        doc(
            total("ExecuteCompiler", 1000),
            total("Frontend", 700, 2),
            total("Backend", 200),
            total("Source", 300, 5),
            total("ParseClass", 50, 4),
            total("InstantiateFunction", 90, 9),
        )
    )
    assert (summary.compiler_us, summary.frontend_us, summary.backend_us, summary.headers_us) == (
        1000, 700, 200, 300,
    )  # fmt: skip
    assert summary.phases == (
        Phase(name="InstantiateFunction", us=90, count=9),
        Phase(name="ParseClass", us=50, count=4),
    )


def test_a_header_that_includes_itself_is_counted_once_per_nesting() -> None:
    """The X-macro pattern: only the outermost entry adds to the inclusive time."""
    events = [*pair("x.h", 20, 40), *pair("x.h", 10, 60), *pair("x.h", 0, 100)]
    assert summarize(doc(*events)).includes == (Include(path="x.h", us=100, self_us=100, count=3),)


def test_the_same_header_twice_in_a_row_is_still_summed() -> None:
    """Siblings are not nested, so both add up."""
    events = [*pair("a.h", 0, 100), *pair("x.h", 10, 30), *pair("x.h", 40, 70)]
    by_path = {i.path: i for i in summarize(doc(*events)).includes}
    assert by_path["x.h"] == Include(path="x.h", us=50, self_us=50, count=2)


def test_equal_intervals_make_the_later_event_the_parent() -> None:
    """Clang writes the inner include first, so the later one of two equal ones is the outer."""
    events = [*pair("in.h", 0, 10), *pair("out.h", 0, 10)]
    by_path = {i.path: i for i in summarize(doc(*events)).includes}
    assert (by_path["out.h"].us, by_path["out.h"].self_us) == (10, 0)
    assert (by_path["in.h"].us, by_path["in.h"].self_us) == (10, 10)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_numbers_that_int_cannot_take_are_skipped(bad: Any) -> None:
    """``Infinity`` in a trace drops that event and leaves the others."""
    events = [
        *pair("ok.h", 0, 10),
        *pair("bad.h", bad, 20),
        {"pid": 1, "tid": 1, "ph": "X", "ts": 0, "dur": bad, "name": "Source",
         "args": {"detail": "bad2.h"}},
        total("Frontend", bad),
        total("Backend", 4),
        {"pid": 1, "tid": 9, "ph": "X", "ts": 0, "dur": 7, "name": "Total Odd",
         "args": {"count": bad}},
    ]  # fmt: skip
    summary = summarize(doc(*events))
    assert [i.path for i in summary.includes] == ["ok.h"]
    assert summary.frontend_us is None
    assert summary.backend_us == 4
    assert summary.phases == (Phase(name="Odd", us=7, count=0),)


def test_booleans_negative_numbers_and_reversed_pairs_are_skipped() -> None:
    events = [
        *pair("ok.h", 50, 150),
        complete("negative.h", 100, -20),
        complete("boolean.h", 100, True),
        *pair("reversed.h", 100, 80),
        total("Frontend", -1),
        total("Backend", True),
        total("Negative", 7, -1),
        total("Boolean", 6, True),
    ]
    summary = summarize(doc(*events))
    assert summary.includes == (Include(path="ok.h", us=100, self_us=100, count=1),)
    assert (summary.frontend_us, summary.backend_us) == (None, None)
    assert summary.phases == (
        Phase(name="Negative", us=7, count=0),
        Phase(name="Boolean", us=6, count=0),
    )


def test_a_missing_total_is_none() -> None:
    """No ``Total`` event, no number; zero would be a claim."""
    summary = summarize(doc(total("Frontend", 5)))
    assert (summary.compiler_us, summary.backend_us, summary.headers_us) == (None, None, None)
    assert summary.frontend_us == 5


def test_a_trace_without_includes_has_none() -> None:
    """Short includes are dropped by the granularity; an empty list is a valid answer."""
    assert summarize(doc()).includes == ()


def test_malformed_events_are_skipped() -> None:
    """Items of the wrong shape do not stop the others from being read."""
    events = ["text", {"name": 3}, {"name": "Source", "ph": "X", "ts": "x"}, total("Backend", 4)]
    assert summarize(doc(*events)).backend_us == 4


@pytest.mark.parametrize(
    "document", [[], "text", None, {}, {"traceEvents": {}}, {"traceEvents": 1}]
)
def test_a_document_that_is_not_a_time_trace_is_refused(document: object) -> None:
    """Another compiler's JSON, or no JSON object at all, raises ``ValueError``."""
    with pytest.raises(ValueError, match="traceEvents"):
        summarize(document)
