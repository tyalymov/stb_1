"""The schedule models waits from files, targets and ctest in the report, each with its reason."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from longpole.core.schedule import add_waits
from longpole.database import Connection
from longpole.run import Command, Run
from tests.support.database import built, edge_facts, rows
from tests.support.runs import build_file, command, listed_test, run_of, target, target_edge
from tests.support.text import normalize


@dataclass(frozen=True, kw_only=True)
class _Wait:
    """A ``waited_for`` edge as the tests read it; ``at`` is the innermost frame of its reason."""

    origin: str
    cause: str
    text: str
    facts: tuple[str, ...]
    at: tuple[int | None, str | None] | None


def _scheduled(tmp_path: Path, run: Run) -> tuple[dict[tuple[str, str], _Wait], list[str]]:
    """The waits of the run by waiter and waited key, and the schedule warnings."""
    with built(tmp_path, run) as conn:
        add_waits(conn)
        return _waits(conn), _warnings(conn)


def _waits(conn: Connection) -> dict[tuple[str, str], _Wait]:
    facts = edge_facts(conn)
    found: dict[tuple[str, str], _Wait] = {}
    for edge_id, waiter, waited, origin, cause, text, line, call, has_at in rows(
        conn,
        "SELECT e.id, s.key, t.key, e.origin, w.cause, e.reason_text, f.line, f.command,"
        " e.reason_backtrace_id IS NOT NULL FROM edges e"
        " JOIN edge_waits w ON w.edge_id = e.id"
        " JOIN nodes s ON s.id = e.source_id JOIN nodes t ON t.id = e.target_id"
        " LEFT JOIN frames f ON f.backtrace_id = e.reason_backtrace_id AND f.position = 0"
        " WHERE e.type = 'waited_for'",
    ):
        at = None
        if has_at:
            frame_line = int(str(line)) if line is not None else None
            frame_call = str(call) if call is not None else None
            at = (frame_line, frame_call)
        found[(str(waiter), str(waited))] = _Wait(
            origin=str(origin),
            cause=str(cause),
            text=normalize(str(text)),
            facts=facts[int(str(edge_id))],
            at=at,
        )
    return found


def _warnings(conn: Connection) -> list[str]:
    return [
        normalize(str(text))
        for (text,) in rows(conn, "SELECT text FROM warnings WHERE source = 'schedule' ORDER BY id")
    ]


def _generated(id_: str, source: str, **kwargs: object) -> Command:
    """A compile of a file the build generated, so its source is in the build tree."""
    return replace(
        command(id_, "compile", source="unused.c", **kwargs),  # type: ignore[arg-type]
        source=build_file(source),
    )


def _discover(conn: Connection, path: str, action: str, command_key: str) -> None:
    """Add a ``discovered`` read of a build file by an action, as the clang plugin does."""
    conn.execute(
        "INSERT INTO edges (type, source_id, source_type, target_id, target_type, origin,"
        " reason_text) SELECT 'reads', f.id, 'file', a.id, 'action', 'measured', 'the trace'"
        " FROM nodes f, nodes a WHERE f.key = ? AND a.key = ?",
        (f"file:build:{path}", action),
    )
    conn.execute("INSERT INTO edge_reads (edge_id, kind) SELECT MAX(id), 'discovered' FROM edges")
    conn.execute(
        "INSERT INTO edge_facts (edge_id, position, fact_type, command_id)"
        " SELECT (SELECT MAX(id) FROM edges), 0, 'command', id FROM commands WHERE key = ?",
        (command_key,),
    )


def test_a_compile_waits_for_the_custom_that_made_its_source_and_a_link_for_its_objects(
    tmp_path: Path,
) -> None:
    """Reads and writes of one file give a ``data`` wait, the commands of both as facts."""
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", start=0, outputs=("gen.c",)),
            _generated("build:2", "gen.c", start=20, target="a", outputs=("gen.o",)),
            command("build:3", "link", start=40, target="a", outputs=("liba.a",)),
            targets=[target("a::@1", "a", artifacts=("liba.a",), generated=("gen.c",))],
        ),
    )
    compile_ = "compile:a::@1:build:gen.c"
    assert set(waits) == {(compile_, "custom:build:gen.c"), ("link:a::@1", compile_)}
    first = waits[(compile_, "custom:build:gen.c")]
    assert first.origin == "modeled"
    assert first.facts == ("command:build:2", "command:build:1")
    assert "reads gen.c, written by custom command gen.c" in first.text
    assert {w.cause for w in waits.values()} == {"data"}
    assert warnings == []


def test_a_link_without_outputs_is_named_by_its_target(tmp_path: Path) -> None:
    """A link that fails before it writes its file records no output."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "compile", start=0, target="a", source="a.c", outputs=("a.o",)),
            command("build:2", "link", start=20, target="a"),
            targets=[target("a::@1", "a", artifacts=("liba.a",))],
        ),
    )
    wait = waits[("link:a::@1", "compile:a::@1:source:a.c")]
    assert wait.text.startswith("link a reads a.o, written by compile a.c")


def _chain() -> Run:
    """A chain: c links b, b links a, a has a custom command; CMake orders c after b after a."""
    return run_of(
        command("build:1", "custom", start=0, duration=10, outputs=("a.h",)),
        command("build:2", "compile", start=20, target="a", source="a.c", outputs=("a.o",)),
        command("build:3", "link", start=30, target="a", outputs=("liba.a",)),
        command("build:4", "compile", start=50, target="b", source="b.c", outputs=("b.o",)),
        command("build:5", "link", start=60, target="b", outputs=("libb.a",)),
        command("build:6", "compile", start=80, target="c", source="c.c", outputs=("c.o",)),
        command("build:7", "link", start=90, target="c", outputs=("libc.a",)),
        targets=[
            target("a::@1", "a", artifacts=("liba.a",), generated=("a.h",)),
            target("b::@1", "b", artifacts=("libb.a",)),
            target("c::@1", "c", artifacts=("libc.a",)),
        ],
        edges=[
            target_edge("links", "c::@1", "b::@1", line=49, command="target_link_libraries"),
            target_edge("depends", "c::@1", "b::@1"),
            target_edge("links", "b::@1", "a::@1", line=40, command="target_link_libraries"),
            target_edge("depends", "b::@1", "a::@1"),
        ],
    )


def test_a_compile_waits_for_the_custom_of_a_target_it_is_ordered_after_transitively(
    tmp_path: Path,
) -> None:
    """C is ordered after a through b; the reason holds the chain and the nearest call.

    The wait follows from the build order, so its cause is ``order``.
    """
    waits, _ = _scheduled(tmp_path, _chain())
    wait = waits[("compile:c::@1:source:c.c", "custom:build:a.h")]
    assert "c after a, through b" in wait.text and "a.h is a command of a" in wait.text
    assert wait.facts == (
        "target_edge:depends c::@1 -> b::@1",
        "target_edge:depends b::@1 -> a::@1",
        "target_edge:links c::@1 -> b::@1",
        "command:build:1",
    )
    assert wait.at == (49, "target_link_libraries")
    assert wait.cause == "order"
    assert ("compile:b::@1:source:b.c", "custom:build:a.h") in waits


def test_a_dependency_that_only_depends_has_no_call_to_point_at(tmp_path: Path) -> None:
    """With no links, orders or compiles_with edge the reason says CMake orders it."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", start=0, outputs=("a.h",)),
            command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
            targets=[target("a::@1", "a", generated=("a.h",)), target("b::@1", "b")],
            edges=[target_edge("depends", "b::@1", "a::@1")],
        ),
    )
    wait = waits[("compile:b::@1:source:b.c", "custom:build:a.h")]
    assert "CMake orders b after a" in wait.text
    assert wait.at is None


def test_a_link_waits_for_the_link_of_a_dependency_and_names_the_call(tmp_path: Path) -> None:
    """The reason is the target edge, printed with its CMakeLists.txt line."""
    waits, _ = _scheduled(tmp_path, _chain())
    wait = waits[("link:c::@1", "link:b::@1")]
    assert "CMakeLists.txt:49 target_link_libraries" in wait.text
    assert wait.facts == (
        "target_edge:depends c::@1 -> b::@1",
        "target_edge:links c::@1 -> b::@1",
    )
    assert wait.at == (49, "target_link_libraries")
    assert waits[("link:b::@1", "link:a::@1")].at == (40, "target_link_libraries")


def test_a_link_waits_for_a_dependency_that_only_the_depends_edge_names(tmp_path: Path) -> None:
    """The File API gives an interface library no ``depends``, so the link has that edge."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[
                target("b::@1", "b", artifacts=("libb.a",)),
                target("i::@1", "i", type_="INTERFACE_LIBRARY"),
                target("c::@1", "c", artifacts=("libc.a",)),
            ],
            edges=[
                target_edge("links", "c::@1", "i::@1", line=7, command="target_link_libraries"),
                target_edge("links", "i::@1", "b::@1"),
                target_edge("depends", "c::@1", "b::@1"),
            ],
        ),
    )
    wait = waits[("link:c::@1", "link:b::@1")]
    assert wait.facts == ("target_edge:depends c::@1 -> b::@1",)
    assert "CMake orders c after b" in wait.text and "CMakeLists.txt" not in wait.text


def test_a_link_with_no_depends_edge_waits_for_no_link(tmp_path: Path) -> None:
    """Links and orders edges only explain; without ``depends`` nothing is ordered."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[target("b::@1", "b"), target("c::@1", "c")],
            edges=[target_edge("links", "c::@1", "b::@1")],
        ),
    )
    assert waits == {}


def _events(*, event_start: int) -> Run:
    """Target b has a link at 40..50 and a build event; target a, its dependency, has a command."""
    return run_of(
        command("build:1", "custom", start=0, duration=10, outputs=("a.h",)),
        command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
        command("build:3", "link", start=40, duration=10, target="b", outputs=("libb.a",)),
        command(
            "build:4", "custom", start=event_start, duration=5, target="b", outputs=("b.stamp",)
        ),
        command("build:5", "custom", start=0, duration=10, target="a", outputs=("a.stamp",)),
        targets=[
            target("a::@1", "a", generated=("a.h",)),
            target("b::@1", "b", artifacts=("libb.a",)),
        ],
        edges=[target_edge("depends", "b::@1", "a::@1")],
    )


def test_a_compile_waits_for_no_build_event_of_its_own_target_or_of_a_dependency(
    tmp_path: Path,
) -> None:
    """Ninja runs PRE_LINK and POST_BUILD in the link edge, so a compile is not ordered after.

    There is no wait to propose, so none is dropped either.
    """
    waits, warnings = _scheduled(tmp_path, _events(event_start=60))
    compile_ = "compile:b::@1:source:b.c"
    assert (compile_, "custom:build:a.h") in waits
    assert (compile_, "custom:build:a.stamp") not in waits
    assert (compile_, "custom:build:b.stamp") not in waits
    assert warnings == []


def test_a_compile_waits_for_every_command_of_a_utility_target(tmp_path: Path) -> None:
    """A utility target has nothing but commands, and Ninja orders a compile after all of them."""
    run = run_of(
        command("build:1", "custom", start=0, target="u", outputs=("u.stamp",)),
        command("build:2", "compile", start=20, target="b", source="b.c", outputs=("b.o",)),
        targets=[target("u::@1", "u", type_="UTILITY"), target("b::@1", "b")],
        edges=[target_edge("depends", "b::@1", "u::@1")],
    )
    waits, _ = _scheduled(tmp_path, run)
    assert ("compile:b::@1:source:b.c", "custom:build:u.stamp") in waits


def test_a_pre_link_command_runs_between_the_compiles_and_the_link(tmp_path: Path) -> None:
    waits, _ = _scheduled(tmp_path, _events(event_start=32))
    assert ("custom:build:b.stamp", "compile:b::@1:source:b.c") in waits
    wait = waits[("link:b::@1", "custom:build:b.stamp")]
    assert "b.stamp is a build event of b, run before its link" in wait.text
    assert wait.facts == ("command:build:4", "target:b::@1")


def test_two_commands_before_a_link_wait_in_their_measured_order(tmp_path: Path) -> None:
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", start=0, target="a"),
            command("build:2", "custom", start=20, target="a"),
            command("build:3", "link", start=40, target="a"),
            targets=[target("a::@1", "a")],
        ),
    )
    first, second = "custom:#build:1", "custom:#build:2"
    assert set(waits) == {(second, first), ("link:a::@1", first), ("link:a::@1", second)}
    assert "is a build event of a, run after custom command" in waits[(second, first)].text
    assert warnings == []


def test_a_utility_target_ends_with_its_commands_and_its_build_events(tmp_path: Path) -> None:
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", start=0, outputs=("u.stamp",)),
            command("build:2", "custom", start=20, target="u", outputs=("post.stamp",)),
            command("build:3", "link", start=40, target="b", outputs=("libb.a",)),
            targets=[
                target("u::@1", "u", type_="UTILITY", generated=("u.stamp",)),
                target("b::@1", "b", artifacts=("libb.a",)),
            ],
            edges=[target_edge("depends", "b::@1", "u::@1")],
        ),
    )
    assert set(waits) == {
        ("custom:build:post.stamp", "custom:build:u.stamp"),
        ("link:b::@1", "custom:build:u.stamp"),
        ("link:b::@1", "custom:build:post.stamp"),
    }


def test_a_build_event_after_the_link_waits_for_it_and_one_before_does_not(
    tmp_path: Path,
) -> None:
    """Only the direction the measured times allow is proposed."""
    after, _ = _scheduled(tmp_path / "after", _events(event_start=60))
    assert ("custom:build:b.stamp", "link:b::@1") in after
    assert ("link:b::@1", "custom:build:b.stamp") not in after
    before, _ = _scheduled(tmp_path / "before", _events(event_start=32))
    assert ("link:b::@1", "custom:build:b.stamp") in before
    assert ("custom:build:b.stamp", "link:b::@1") not in before


def test_a_custom_command_waits_for_what_the_targets_of_its_target_end_with(
    tmp_path: Path,
) -> None:
    """Ninja gives a custom command the outputs of the targets its target is ordered after."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
            command("build:2", "custom", start=20, outputs=("gen.c",)),
            targets=[
                target("a::@1", "a", artifacts=("liba.a",)),
                target("b::@1", "b", generated=("gen.c",)),
            ],
            edges=[target_edge("depends", "b::@1", "a::@1")],
        ),
    )
    wait = waits[("custom:build:gen.c", "link:a::@1")]
    assert "CMake orders b after a" in wait.text and "gen.c is a command of b" in wait.text
    assert wait.facts == ("target_edge:depends b::@1 -> a::@1", "command:build:2")


def test_a_build_event_waits_for_the_link_of_its_target(tmp_path: Path) -> None:
    """A custom command that names its target and ran after the link is a POST_BUILD."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
            command("build:2", "custom", start=20, target="a", outputs=("a.stamp",)),
            targets=[target("a::@1", "a", artifacts=("liba.a",))],
        ),
    )
    wait = waits[("custom:build:a.stamp", "link:a::@1")]
    assert "run after its link" in wait.text
    assert wait.facts == ("command:build:2", "target:a::@1")


@pytest.mark.parametrize(
    ("event", "link", "pair"),
    [
        ((0, 1), (1, 1), ("link:a::@1", "custom:build:a.stamp")),
        ((1, 1), (0, 1), ("custom:build:a.stamp", "link:a::@1")),
        ((0, 2), (1, 2), ("link:a::@1", "custom:build:a.stamp")),
        ((1, 2), (0, 2), ("custom:build:a.stamp", "link:a::@1")),
        ((0, 1), (0, 1), None),
    ],
)
def test_a_short_build_event_and_link_wait_in_their_measured_order(
    tmp_path: Path,
    event: tuple[int, int],
    link: tuple[int, int],
    pair: tuple[str, str] | None,
) -> None:
    """Each command is (start, duration), so short that the tolerance allows both directions."""
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=link[0], duration=link[1], target="a"),
            command(
                "build:2",
                "custom",
                start=event[0],
                duration=event[1],
                target="a",
                outputs=("a.stamp",),
            ),
            targets=[target("a::@1", "a")],
        ),
    )
    assert list(waits) == ([] if pair is None else [pair])
    assert warnings == []


@pytest.mark.parametrize("duration", [1, 10])
def test_a_custom_command_of_two_dependent_targets_does_not_wait_for_itself(
    tmp_path: Path, duration: int
) -> None:
    """Gen.h is a command of b and also what a, which b depends on, ends with."""
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", duration=duration, outputs=("gen.h",)),
            targets=[
                target("a::@1", "a", generated=("gen.h",)),
                target("b::@1", "b", generated=("gen.h",)),
            ],
            edges=[target_edge("depends", "b::@1", "a::@1")],
        ),
    )
    assert waits == {}
    assert warnings == []


def _tests(second_start: int) -> Run:
    return run_of(
        command("test:1", "test", session="test", start=0, test_name="one"),
        command("test:2", "test", session="test", start=second_start, test_name="two"),
        command("test:3", "test", session="test", start=40, test_name="three"),
    )


def test_tests_that_never_overlapped_wait_for_each_other_in_order(tmp_path: Path) -> None:
    """Ctest without -j; each test waits for the one that started before it (``session``)."""
    waits, _ = _scheduled(tmp_path, _tests(20))
    assert set(waits) == {("test:two", "test:one"), ("test:three", "test:two")}
    wait = waits[("test:two", "test:one")]
    assert "one after another" in wait.text
    assert wait.facts == ("command:test:1", "command:test:2")
    assert {w.cause for w in waits.values()} == {"session"}


def test_tests_that_started_together_wait_in_command_order(tmp_path: Path) -> None:
    run = run_of(
        command("test:9", "test", session="test", duration=0, test_name="z"),
        command("test:10", "test", session="test", test_name="a"),
    )
    waits, _ = _scheduled(tmp_path, run)
    assert set(waits) == {("test:a", "test:z")}


def test_tests_that_overlapped_wait_for_nothing(tmp_path: Path) -> None:
    """With ctest -j the order says nothing."""
    waits, _ = _scheduled(tmp_path, _tests(5))
    assert waits == {}


def test_a_test_waits_for_the_link_of_its_program_at_its_add_test(tmp_path: Path) -> None:
    """The test reads the program, so the wait has the backtrace of that read: the add_test."""
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, target="app", outputs=("app",)),
            command("test:1", "test", session="test", start=40, test_name="runs"),
            targets=[target("app::@1", "app", type_="EXECUTABLE", artifacts=("app",))],
            tests=[listed_test("runs", "app", line=12)],
        ),
    )
    wait = waits[("test:runs", "link:app::@1")]
    assert "test runs reads app, written by link app" in wait.text
    assert wait.facts == ("test:runs", "command:build:1")
    assert wait.at == (12, "add_test")


def test_a_data_reason_beats_an_order_reason_for_the_same_pair(tmp_path: Path) -> None:
    """A compile of its own target's generated source: the file is the better reason.

    The ``order`` rule gives the same pair, as the custom command is one of the
    compile's own target; the ``data`` rule wins.
    """
    waits, _ = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "custom", start=0, outputs=("gen.c",)),
            _generated("build:2", "gen.c", start=20, target="a", outputs=("gen.o",)),
            targets=[target("a::@1", "a", generated=("gen.c",))],
        ),
    )
    wait = waits[("compile:a::@1:build:gen.c", "custom:build:gen.c")]
    assert "reads gen.c, written by" in wait.text
    assert wait.cause == "data"


def test_a_wait_that_the_measured_times_rule_out_is_dropped_with_a_warning(
    tmp_path: Path,
) -> None:
    """The model over-approximates; c's link started before b's ended, so there is no wait."""
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            command("build:1", "link", start=0, duration=100, target="b", outputs=("libb.a",)),
            command("build:2", "link", start=20, target="c", outputs=("libc.a",)),
            targets=[
                target("b::@1", "b", artifacts=("libb.a",)),
                target("c::@1", "c", artifacts=("libc.a",)),
            ],
            edges=[
                target_edge("links", "c::@1", "b::@1", line=3, command="target_link_libraries"),
                target_edge("depends", "c::@1", "b::@1"),
            ],
        ),
    )
    assert waits == {}
    [warning] = warnings
    assert "1 order waits dropped" in warning


def test_a_cycle_is_broken_with_a_warning(tmp_path: Path) -> None:
    """Two compiles that read each other's output cannot both wait; one edge goes."""
    waits, warnings = _scheduled(
        tmp_path,
        run_of(
            _generated("build:1", "y.c", target="a", outputs=("x.c",), duration=0),
            _generated("build:2", "x.c", target="a", outputs=("y.c",), duration=0),
            targets=[target("a::@1", "a")],
        ),
    )
    assert len(waits) == 1
    [warning] = warnings
    assert "closes a cycle" in warning


def test_a_compile_waits_for_the_writer_of_a_header_a_plugin_found(tmp_path: Path) -> None:
    """The core alone gives the pair ``order``; a discovered read makes it ``data``."""
    run = run_of(
        command("build:1", "custom", start=0, outputs=("gen.h",)),
        command("build:2", "compile", start=20, target="a", source="a.c"),
        targets=[target("a::@1", "a", generated=("gen.h",))],
    )
    pair = ("compile:a::@1:source:a.c", "custom:build:gen.h")
    alone, _ = _scheduled(tmp_path / "alone", run)
    assert alone[pair].cause == "order"

    with built(tmp_path / "read", run) as conn:
        _discover(conn, "gen.h", pair[0], "build:2")
        add_waits(conn)
        wait = _waits(conn)[pair]
    assert wait.cause == "data"
    assert "reads gen.h, written by custom command gen.h" in wait.text
    assert wait.facts == ("command:build:2", "command:build:1")


def test_a_compile_that_reads_a_file_it_writes_does_not_wait_for_itself(tmp_path: Path) -> None:
    """A plugin finds that the compile read a header it wrote itself."""
    run = run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("gen.h",)),
        targets=[target("a::@1", "a")],
    )
    with built(tmp_path, run) as conn:
        _discover(conn, "gen.h", "compile:a::@1:source:a.c", "build:1")
        add_waits(conn)
        assert _waits(conn) == {}
        assert _warnings(conn) == []
