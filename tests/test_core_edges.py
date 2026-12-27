"""The edges step of the core joins actions, files and targets in the report by the facts."""

from __future__ import annotations

import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from longpole import core
from longpole.database import Connection
from tests.support.database import built, edge_facts, report_db, rows
from tests.support.runs import command, listed_test, run_of, sample_run, target, target_edge
from tests.support.text import normalize

LIB = target("a::@1", "a", artifacts=("liba.a",))
APP = target("app::@1", "app", type_="EXECUTABLE", artifacts=("app",))

Edges = dict[tuple[str, str], tuple[str, tuple[str, ...]]]


def _edges(conn: Connection, type_: str, kind: str = "") -> Edges:
    """Origin and facts of the edges of one type, by source and target key.

    With ``kind``, only edges with an action of that kind at either end.
    """
    facts = edge_facts(conn)
    found: Edges = {}
    for edge_id, source, target_, origin in rows(
        conn,
        "SELECT e.id, s.key, t.key, e.origin FROM edges e JOIN nodes s ON s.id = e.source_id"
        f" JOIN nodes t ON t.id = e.target_id WHERE e.type = '{type_}'",
    ):
        ends = (str(source), str(target_))
        if not kind or any(end.startswith(f"{kind}:") for end in ends):
            found[ends] = (str(origin), facts[int(str(edge_id))])
    return found


def _reasons(conn: Connection, type_: str) -> list[str]:
    """The reason texts of the edges of one type, normalized."""
    return [
        normalize(str(text))
        for (text,) in rows(conn, f"SELECT reason_text FROM edges WHERE type = '{type_}'")
    ]


def _warnings(conn: Connection) -> list[str]:
    """The warnings of the graph steps, normalized, in the order they were written."""
    return [
        normalize(str(text))
        for (text,) in rows(conn, "SELECT text FROM warnings WHERE source = 'graph' ORDER BY id")
    ]


def test_a_compile_belongs_to_its_target_reads_its_source_and_writes_its_object(
    tmp_path: Path,
) -> None:
    """All three edges are measured and point at the command; the read is explicit."""
    run = run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)),
        targets=[LIB],
    )
    action = "compile:a::@1:source:a.c"
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to") == {
            (action, "target:a::@1"): ("measured", ("command:build:1",))
        }
        assert _edges(conn, "reads") == {
            ("file:source:a.c", action): ("measured", ("command:build:1",))
        }
        assert _edges(conn, "writes") == {
            (action, "file:build:a.o"): ("measured", ("command:build:1",))
        }
        assert rows(conn, "SELECT kind FROM edge_reads") == [("explicit",)]
        assert "build:1 names target a" in _reasons(conn, "belongs_to")[0]
        assert "build:1 compiled a.c" in _reasons(conn, "reads")[0]
        assert rows(
            conn,
            "SELECT n.key, f.generated FROM files f JOIN nodes n ON n.id = f.node_id"
            " ORDER BY n.key",
        ) == [("file:build:a.o", 1), ("file:build:liba.a", 0), ("file:source:a.c", 0)]
        assert rows(conn, "SELECT DISTINCT plugin_id FROM edges") == [(None,)]


def test_the_link_output_and_the_artifact_are_one_node(tmp_path: Path) -> None:
    """The File API's artifact and the link's output name the same path."""
    run = run_of(command("build:1", "link", target="a", outputs=("liba.a",)), targets=[LIB])
    with built(tmp_path, run) as conn:
        assert _edges(conn, "writes") == {
            ("link:a::@1", "file:build:liba.a"): ("measured", ("command:build:1",))
        }
        assert _edges(conn, "artifact_of") == {
            ("file:build:liba.a", "target:a::@1"): ("measured", ("target:a::@1",))
        }
        assert "the File API lists liba.a as an artifact of a" in _reasons(conn, "artifact_of")[0]
        assert rows(conn, "SELECT key FROM nodes WHERE type = 'file'") == [("file:build:liba.a",)]


def test_every_command_that_wrote_a_file_is_a_fact_of_its_edge(tmp_path: Path) -> None:
    """``ar`` and ``ranlib`` both write the archive; the reason names the action."""
    run = run_of(
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        command("build:1", "link", start=0, target="a", outputs=("liba.a",)),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "writes")[("link:a::@1", "file:build:liba.a")][1] == (
            "command:build:1",
            "command:build:2",
        )
        assert _reasons(conn, "writes") == ["link:a::@1 wrote liba.a"]


def test_a_file_written_by_two_actions_warns_and_keeps_both_sizes(tmp_path: Path) -> None:
    """Two custom commands with different outputs list one file; each writer's size stays."""
    first = command("build:1", "custom", start=0, outputs=("g.c", "shared.h"))
    second = command("build:2", "custom", start=50, outputs=("h.c", "shared.h"))
    with built(tmp_path, run_of(first, second)) as conn:
        assert len(_edges(conn, "writes")) == 4
        [warning] = _warnings(conn)
        assert (
            "build:shared.h is written by custom:build:g.c,build:shared.h,"
            " custom:build:h.c,build:shared.h"
        ) in warning
        assert rows(
            conn,
            "SELECT c.key, o.size_bytes FROM command_outputs o JOIN commands c"
            " ON c.id = o.command_id JOIN paths p ON p.id = o.path_id"
            " WHERE p.path = 'shared.h' ORDER BY c.key",
        ) == [("build:1", 100), ("build:2", 100)]


def test_an_imported_target_has_no_artifact_edge_and_a_test_listing_adds_nothing(
    tmp_path: Path,
) -> None:
    """Imported artifacts are outside the build; a listed test that did not run adds nothing."""
    imported = target("i::@2", "i", imported=True, artifacts=("libi.a",))
    with built(tmp_path, run_of(targets=[imported], tests=[listed_test("t")])) as conn:
        assert rows(conn, "SELECT count(*) FROM edges") == [(0,)]
        assert rows(conn, "SELECT type, key FROM nodes") == [("target", "target:i::@2")]
        assert _warnings(conn) == []


def test_a_link_reads_the_objects_its_own_target_compiled(tmp_path: Path) -> None:
    """Matched from the target named by each command; the link's command line is never read."""
    run = run_of(
        command("build:1", "compile", target="a", source="x.c", outputs=("x.o",)),
        command("build:2", "compile", target="a", source="y.c", outputs=("y.obj", "y.gcm")),
        command("build:3", "link", start=50, target="a", outputs=("liba.a",)),
        command("build:4", "compile", target="a", source="pch.cxx", outputs=("pch.hxx.gch",)),
        targets=[LIB],
    )
    link = "link:a::@1"
    facts = {
        "file:build:x.o": ("command:build:1", "command:build:3"),
        "file:build:y.obj": ("command:build:2", "command:build:3"),
    }
    with built(tmp_path, run) as conn:
        assert _edges(conn, "reads", "link") == {
            (file, link): ("matched", fact) for file, fact in facts.items()
        }
        assert rows(
            conn,
            "SELECT DISTINCT r.kind FROM edge_reads r JOIN edges e ON e.id = r.edge_id"
            " JOIN nodes n ON n.id = e.target_id WHERE n.key = 'link:a::@1'",
        ) == [("explicit",)]
        written = {file for _, file in _edges(conn, "writes")}
        assert {"file:build:y.gcm", "file:build:pch.hxx.gch"} <= written


def test_a_failed_command_writes_nothing(tmp_path: Path) -> None:
    """Its outputs stay in ``command_outputs``; an unknown result is no failure."""
    run = run_of(
        command("build:1", "custom", outputs=("g.c", "shared.h")),
        command("build:2", "custom", start=20, outputs=("h.c", "shared.h"), result=1),
        command("build:3", "custom", start=40, outputs=("u.txt",), result=None),
        command("build:4", "compile", target="a", source="x.c", outputs=("x.o",), result=1),
        command("build:5", "link", start=60, target="a", outputs=("liba.a",), result=1),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert set(_edges(conn, "writes")) == {
            ("custom:build:g.c,build:shared.h", "file:build:g.c"),
            ("custom:build:g.c,build:shared.h", "file:build:shared.h"),
            ("custom:build:u.txt", "file:build:u.txt"),
        }
        assert _edges(conn, "reads", "link") == {}
        assert _warnings(conn) == []
        assert rows(
            conn,
            "SELECT p.path, f.generated FROM files f JOIN paths p ON p.id = f.path_id"
            " WHERE p.root = 'build' ORDER BY p.path",
        ) == [("g.c", 1), ("liba.a", 0), ("shared.h", 1), ("u.txt", 1)]
        assert rows(conn, "SELECT count(*) FROM command_outputs") == [(7,)]


def test_objects_of_another_target_are_not_guessed(tmp_path: Path) -> None:
    """An OBJECT library's objects reach a link only through a fact the run lacks."""
    run = run_of(
        command("build:1", "compile", target="obj", source="o.c", outputs=("o.o",)),
        command("build:2", "link", start=50, target="a", outputs=("a.out",)),
        targets=[target("o::@1", "obj"), target("a::@2", "a")],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "reads", "link") == {}


def test_a_target_the_run_does_not_know_or_shares_ties_no_command(tmp_path: Path) -> None:
    """Without one target of the name, compiles and links get no ``belongs_to``."""
    run = run_of(
        command("build:1", "compile", target="ghost", source="g.c"),
        command("build:2", "link", target="a"),
        targets=[LIB, target("a::@2", "a")],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to") == {}


def test_a_link_between_targets_is_no_edge(tmp_path: Path) -> None:
    """Target dependencies stay facts in target_edges; the schedule reads them there."""
    run = run_of(
        command("build:1", "link", target="a"),
        targets=[LIB, target("b::@1", "b")],
        edges=[target_edge("links", "a::@1", "b::@1")],
    )
    with built(tmp_path, run) as conn:
        assert rows(conn, "SELECT type FROM edges ORDER BY type") == [
            ("artifact_of",),
            ("belongs_to",),
        ]


def test_a_custom_command_naming_its_target_is_measured(tmp_path: Path) -> None:
    """A build-event snippet carries the target name."""
    run = run_of(
        command("build:1", "custom", target="a", outputs=("post.txt",)),
        targets=[target("a::@1", "a")],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "custom") == {
            ("custom:build:post.txt", "target:a::@1"): ("measured", ("command:build:1",))
        }


def test_a_custom_command_making_a_generated_source_is_matched(tmp_path: Path) -> None:
    """No target in the snippet; the target lists the output as a generated source."""
    run = run_of(
        command("build:1", "custom", outputs=("gen.c",)),
        targets=[target("a::@1", "a", generated=("gen.c",))],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "custom") == {
            ("custom:build:gen.c", "target:a::@1"): (
                "matched",
                ("command:build:1", "target:a::@1"),
            )
        }
        assert (
            "custom:build:gen.c makes a generated source of target a::@1"
            in (_reasons(conn, "belongs_to")[0])
        )


def test_a_custom_command_shared_by_two_targets_belongs_to_both(tmp_path: Path) -> None:
    """One edge per target that lists the file."""
    run = run_of(
        command("build:1", "custom", outputs=("gen.h",)),
        targets=[
            target("a::@1", "a", generated=("gen.h",)),
            target("b::@2", "b", generated=("gen.h",)),
        ],
    )
    with built(tmp_path, run) as conn:
        assert {t for _, t in _edges(conn, "belongs_to", "custom")} == {
            "target:a::@1",
            "target:b::@2",
        }


def test_an_unmatched_custom_command_has_no_edge(tmp_path: Path) -> None:
    """Nothing says whose it is, so nothing is claimed."""
    run = run_of(
        command("build:1", "custom", outputs=("stray.txt",)),
        command("build:2", "custom"),
        targets=[target("a::@1", "a", generated=("gen.c",))],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "custom") == {}


def test_a_custom_command_behind_a_custom_target_is_matched_through_its_rule_file(
    tmp_path: Path,
) -> None:
    """The target lists ``hdr.h.rule`` and not ``hdr.h``; the ``.rule`` names the output."""
    run = run_of(
        command("build:1", "custom", outputs=("sub/hdr.h",)),
        targets=[
            target("h::@1", "headers", type_="UTILITY", generated=("sub/hdr.h.rule",)),
            target("o::@2", "other", generated=("hdr.h.rule",)),
        ],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "custom") == {
            ("custom:build:sub/hdr.h", "target:h::@1"): (
                "matched",
                ("command:build:1", "target:h::@1"),
            )
        }
        [reason] = _reasons(conn, "belongs_to")
        assert "makes sub/hdr.h, and target h::@1 lists sub/hdr.h.rule as a source" in reason


def test_a_target_listing_both_the_output_and_its_rule_gets_one_edge(tmp_path: Path) -> None:
    """The listed source is the stronger fact; the rule adds nothing."""
    run = run_of(
        command("build:1", "custom", outputs=("gen.h",)),
        targets=[target("a::@1", "a", generated=("gen.h", "gen.h.rule"))],
    )
    with built(tmp_path, run) as conn:
        assert list(_edges(conn, "belongs_to", "custom").values()) == [
            ("matched", ("command:build:1", "target:a::@1"))
        ]


def test_a_command_naming_an_unknown_or_shared_target_is_warned_about(tmp_path: Path) -> None:
    """No edge for either, and the warning says which."""
    run = run_of(
        command("build:1", "custom", target="ghost", outputs=("x.txt",)),
        command("build:2", "custom", target="twin", outputs=("y.txt",)),
        targets=[target("t1::@1", "twin"), target("t2::@2", "twin")],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "custom") == {}
        # The actions step has already warned about twin, so the edges step does not again.
        shared, ghost = _warnings(conn)
        assert "twin belongs to several targets; commands not tied" in shared
        assert "build:1 names target ghost, which the run lacks" in ghost


def test_a_test_running_a_built_program_belongs_to_its_target_and_reads_it(
    tmp_path: Path,
) -> None:
    """The listing's program is the target's artifact: an explicit read, matched from the test."""
    run = run_of(
        command("test:1", "test", session="test", test_name="smoke"),
        targets=[APP],
        tests=[listed_test("smoke", "app", line=12)],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "test") == {
            ("test:smoke", "target:app::@1"): ("matched", ("test:smoke", "target:app::@1"))
        }
        assert _edges(conn, "reads", "test") == {
            ("file:build:app", "test:smoke"): ("matched", ("test:smoke",))
        }
        assert rows(conn, "SELECT kind FROM edge_reads") == [("explicit",)]
        assert "test smoke runs app, an artifact of app::@1" in _reasons(conn, "belongs_to")[0]


def test_a_script_test_belongs_to_no_target_and_reads_no_program(tmp_path: Path) -> None:
    """A program that no target produces gives neither edge."""
    run = run_of(
        command("test:1", "test", session="test", test_name="script"),
        targets=[APP],
        tests=[listed_test("script", "check.sh", line=13), listed_test("bare")],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "belongs_to", "test") == {}
        assert _edges(conn, "reads", "test") == {}


def test_defined_in_points_at_the_add_test_frame(tmp_path: Path) -> None:
    """The edge goes to CMakeLists.txt; its backtrace gives the line of add_test."""
    run = run_of(
        command("test:1", "test", session="test", test_name="smoke"),
        tests=[listed_test("smoke", line=12)],
    )
    with built(tmp_path, run) as conn:
        assert _edges(conn, "defined_in") == {
            ("test:smoke", "file:source:CMakeLists.txt"): ("measured", ("test:smoke",))
        }
        assert rows(
            conn,
            "SELECT p.path, f.line, f.command FROM edges e"
            " JOIN frames f ON f.backtrace_id = e.reason_backtrace_id AND f.position = 0"
            " JOIN paths p ON p.id = f.path_id WHERE e.type = 'defined_in'",
        ) == [("CMakeLists.txt", 12, "add_test")]
        assert (
            "the test listing puts add_test at CMakeLists.txt:12"
            in (_reasons(conn, "defined_in")[0])
        )


@pytest.mark.parametrize(("ran", "tied"), [(None, True), ("release", True), ("Debug", False)])
def test_a_test_run_is_tied_unless_its_configuration_differs_from_the_listed_one(
    tmp_path: Path, ran: str | None, tied: bool
) -> None:
    """``ctest`` without ``-C`` records none, and CMake ignores the case of a name."""
    run = run_of(
        command("test:1", "test", session="test", test_name="smoke", config=ran),
        targets=[APP],
        tests=[replace(listed_test("smoke", "app"), config="Release")],
    )
    with built(tmp_path, run) as conn:
        assert bool(_edges(conn, "reads", "test")) == tied


def test_a_test_that_ran_without_a_listing_entry_warns_and_gets_no_edge(tmp_path: Path) -> None:
    """Only the listing says where a test is defined."""
    run = run_of(command("test:1", "test", session="test", test_name="ghost"))
    with built(tmp_path, run) as conn:
        assert rows(conn, "SELECT count(*) FROM edges") == [(0,)]
        [warning] = _warnings(conn)
        assert "test ghost ran but is not in the test listing" in warning


def test_a_listed_test_that_did_not_run_makes_no_node_and_no_warning(tmp_path: Path) -> None:
    """The listing alone adds no action and no edge to the test."""
    run = run_of(targets=[APP], tests=[listed_test("later", "app", line=14)])
    with built(tmp_path, run) as conn:
        assert rows(conn, "SELECT count(*) FROM actions") == [(0,)]
        assert _warnings(conn) == []


def test_one_target_with_two_thousand_compiles_is_built_in_seconds(tmp_path: Path) -> None:
    """The rules join on indexed columns, so the work grows with the run and not its square."""
    count = 2000
    compiles = [
        command(f"build:{i}", "compile", target="big", source=f"s{i}.c", outputs=(f"s{i}.o",))
        for i in range(count)
    ]
    link = command("build:link", "link", start=100, target="big", outputs=("libbig.a",))
    run = run_of(*compiles, link, targets=[target("big::@1", "big", artifacts=("libbig.a",))])
    started = time.monotonic()
    with built(tmp_path, run) as conn:
        elapsed = time.monotonic() - started
        assert len(_edges(conn, "reads", "link")) == count
    assert elapsed < 10, f"the report took {elapsed:.1f} s"


def test_edge_ids_of_a_rule_follow_the_actions(tmp_path: Path) -> None:
    """The edge ids of each rule go action by action, whatever plan the query takes.

    The commands are written in reverse, so the command ids, and with them the order a
    plan meets the actions in, run against the action ids. An edge goes by its action end,
    and artifact_of, which has none, by its target.
    """
    run = sample_run()
    with built(tmp_path, replace(run, commands=run.commands[::-1])) as conn:
        found = rows(
            conn,
            "SELECT e.type, e.origin,"
            " CASE WHEN s.type = 'action' THEN e.source_id ELSE e.target_id END"
            " FROM edges e JOIN nodes s ON s.id = e.source_id ORDER BY e.id",
        )
    by_rule: dict[tuple[str, str], list[int]] = {}
    for type_, origin, node_id in found:
        by_rule.setdefault((str(type_), str(origin)), []).append(int(str(node_id)))
    assert len(by_rule[("belongs_to", "measured")]) == 6
    assert {rule: ids for rule, ids in by_rule.items() if ids != sorted(ids)} == {}


def test_every_reads_edge_has_a_kind_and_every_edge_a_fact(tmp_path: Path) -> None:
    """The rules the schema cannot hold, over the sample chain build."""
    with closing(report_db(tmp_path, sample_run())) as conn:
        core.build(conn)
        assert (
            rows(
                conn,
                "SELECT e.id FROM edges e WHERE (e.type = 'reads')"
                " <> EXISTS (SELECT 1 FROM edge_reads r WHERE r.edge_id = e.id)",
            )
            == []
        )
        assert (
            rows(
                conn,
                "SELECT e.id FROM edges e"
                " WHERE NOT EXISTS (SELECT 1 FROM edge_facts f WHERE f.edge_id = e.id)",
            )
            == []
        )
        assert rows(conn, "SELECT count(*) FROM edges") == [(23,)]
        assert (
            rows(
                conn,
                "SELECT n.key FROM nodes n"
                " WHERE (SELECT count(*) FROM actions WHERE node_id = n.id)"
                " + (SELECT count(*) FROM files WHERE node_id = n.id)"
                " + (SELECT count(*) FROM targets WHERE node_id = n.id) <> 1",
            )
            == []
        )
