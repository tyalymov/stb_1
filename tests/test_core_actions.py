"""The actions step of the core groups commands into actions with stable keys in the report."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from longpole.database import Connection, Value
from tests.support.database import built, rows
from tests.support.runs import command, listed_test, run_of, target, target_edge
from tests.support.text import normalize

LIB = target("a::@1", "a", artifacts=("liba.a",))


def _actions(conn: Connection) -> dict[str, tuple[Value, ...]]:
    """Kind, session kind, outcome and listed test name of each action, by key."""
    found = rows(
        conn,
        "SELECT n.key, a.kind, s.kind, a.outcome, t.name FROM actions a"
        " JOIN nodes n ON n.id = a.node_id JOIN sessions s ON s.id = a.session_id"
        " LEFT JOIN tests t ON t.id = a.test_id",
    )
    return {str(row[0]): row[1:] for row in found}


def _commands(conn: Connection) -> dict[str, tuple[str, ...]]:
    """The keys of the commands of each action, in the order they started, by action key."""
    found: dict[str, tuple[str, ...]] = {}
    for action, key in rows(
        conn,
        "SELECT n.key, c.key FROM commands c JOIN nodes n ON n.id = c.action_id"
        " ORDER BY c.start_ms, c.id",
    ):
        found[str(action)] = (*found.get(str(action), ()), str(key))
    return found


def _warnings(conn: Connection) -> list[str]:
    """The warnings of the graph steps, normalized, in the order they were written."""
    return [
        normalize(str(text))
        for (text,) in rows(conn, "SELECT text FROM warnings WHERE source = 'graph' ORDER BY id")
    ]


def test_a_compile_is_keyed_by_target_and_source_and_its_commands_keep_the_facts(
    tmp_path: Path,
) -> None:
    """The action points at its command; source, language and outputs stay with the command."""
    run = run_of(
        command(
            "build:1",
            "compile",
            target="a",
            source="a.c",
            outputs=("a.o",),
            language="C",
            config="Debug",
        ),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert _actions(conn) == {
            "compile:a::@1:source:a.c": ("compile", "build", "executed", None)
        }
        assert _commands(conn) == {"compile:a::@1:source:a.c": ("build:1",)}
        assert rows(
            conn,
            "SELECT s.root, s.path, c.language, c.config, o.root, o.path FROM commands c"
            " JOIN nodes n ON n.id = c.action_id JOIN paths s ON s.id = c.source_path_id"
            " JOIN command_outputs co ON co.command_id = c.id JOIN paths o ON o.id = co.path_id",
        ) == [("source", "a.c", "C", "Debug", "build", "a.o")]


def test_ar_and_ranlib_are_one_link(tmp_path: Path) -> None:
    """Two link commands of a target make one action in the order they ran."""
    run = run_of(
        command("build:2", "link", start=20, target="a", outputs=("liba.a",)),
        command("build:1", "link", start=10, target="a", outputs=("liba.a",)),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert _commands(conn) == {"link:a::@1": ("build:1", "build:2")}


def test_a_repeated_test_is_one_action_and_the_last_run_decides(tmp_path: Path) -> None:
    """``ctest --repeat`` runs a test again; the last result is the verdict."""
    run = run_of(
        command("test:1", "test", session="test", start=0, test_name="t", result=1),
        command("test:2", "test", session="test", start=10, test_name="t", result=0),
        command("test:3", "test", session="test", start=20, test_name="u", result=1),
        command("test:4", "test", session="test", start=30, test_name="v", result=None),
        tests=[listed_test("t"), listed_test("u")],
    )
    with built(tmp_path, run) as conn:
        assert _commands(conn)["test:t"] == ("test:1", "test:2")
        assert _actions(conn) == {
            "test:t": ("test", "test", "executed", "t"),
            "test:u": ("test", "test", "failed", "u"),
            "test:v": ("test", "test", "executed", None),
        }


def test_runs_that_started_together_are_ordered_by_command_number(tmp_path: Path) -> None:
    run = run_of(
        command("test:9", "test", session="test", test_name="t", result=1),
        command("test:10", "test", session="test", test_name="t", result=0),
    )
    with built(tmp_path, run) as conn:
        assert _actions(conn) == {"test:t": ("test", "test", "executed", None)}


@pytest.mark.parametrize("config", ["Debug", "Release"])
def test_runs_of_a_name_listed_twice_stay_apart_with_no_listed_test(
    tmp_path: Path, config: str
) -> None:
    """CMake allows a test name once per directory, and ctest runs both."""
    run = run_of(
        command("test:1", "test", session="test", test_name="check", config=config, result=1),
        command("test:2", "test", session="test", start=10, test_name="check", config=config),
        tests=[replace(listed_test("check", p), config="Debug") for p in ("a/check", "b/check")],
    )
    with built(tmp_path, run) as conn:
        assert _actions(conn) == {
            "test:check#test:1": ("test", "test", "failed", None),
            "test:check#test:2": ("test", "test", "executed", None),
        }
        assert _warnings(conn) == [
            "test:check is listed several times; runs kept apart, no program or target"
        ]


def test_a_test_name_cannot_pass_for_a_run_of_a_shared_name(tmp_path: Path) -> None:
    run = run_of(
        command("test:1", "test", session="test", test_name="check"),
        command("test:2", "test", session="test", start=10, test_name="check#test:1"),
        tests=[listed_test("check", "a/check"), listed_test("check", "b/check")],
    )
    with built(tmp_path, run) as conn:
        assert _commands(conn) == {
            "test:check#test:1": ("test:1",),
            "test:check\\#test:1": ("test:2",),
        }


def test_only_a_test_command_is_tied_to_a_listed_test(tmp_path: Path) -> None:
    """A snippet of any role may name a test."""
    run = run_of(
        command("build:1", "compile", target="a", source="a.c", test_name="fast"),
        targets=[LIB],
        tests=[listed_test("fast")],
    )
    with built(tmp_path, run) as conn:
        assert _actions(conn) == {
            "compile:a::@1:source:a.c": ("compile", "build", "executed", None)
        }


def test_an_action_failed_when_its_last_command_exited_non_zero(tmp_path: Path) -> None:
    run = run_of(
        command("build:1", "compile", target="a", source="a.c", outputs=("a.o",), result=1),
        command("build:2", "link", start=10, target="a", outputs=("liba.a",), result=None),
        command("test:1", "test", session="test", start=0, test_name="t", result=1),
        command("test:2", "test", session="test", start=10, test_name="t", result=0),
        command("test:3", "test", session="test", start=20, test_name="u", result=2),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert {key: values[2] for key, values in _actions(conn).items()} == {
            "compile:a::@1:source:a.c": "failed",
            "link:a::@1": "executed",
            "test:t": "executed",
            "test:u": "failed",
        }


def test_custom_commands_are_keyed_by_their_outputs(tmp_path: Path) -> None:
    """Same outputs, in any order, are one action; no outputs means one action per command."""
    run = run_of(
        command("build:1", "custom", start=0, outputs=("g.c", "g.h")),
        command("build:2", "custom", start=5, outputs=("g.h", "g.c")),
        command("build:3", "custom", start=6, outputs=("other.c",)),
        command("build:4", "custom", start=7),
        command("build:5", "custom", start=8),
        command("build:6", "custom", start=9, outputs=("a,build:b",)),
        command("build:7", "custom", start=10, outputs=("a", "b")),
    )
    with built(tmp_path, run) as conn:
        assert _commands(conn) == {
            "custom:build:g.c,build:g.h": ("build:1", "build:2"),
            "custom:build:other.c": ("build:3",),
            "custom:#build:4": ("build:4",),
            "custom:#build:5": ("build:5",),
            "custom:build:a\\,build:b": ("build:6",),
            "custom:build:a,build:b": ("build:7",),
        }


def test_wrappers_and_configure_make_no_action(tmp_path: Path) -> None:
    """They stay in commands with no action; nothing is said about them."""
    run = run_of(
        command("configure:0", "configure", session="configure"),
        command("configure:1", "generate", session="configure"),
        command("build:0", "build"),
        command("build:1", "cmakeBuild"),
        command("test:0", "ctest", session="test"),
    )
    with built(tmp_path, run) as conn:
        assert rows(conn, "SELECT count(*) FROM nodes") == [(0,)]
        assert rows(conn, "SELECT count(*) FROM commands WHERE action_id IS NULL") == [(5,)]
        assert _warnings(conn) == []


def test_install_is_one_action_and_a_wrapper_stands_in_only_without_script_commands(
    tmp_path: Path,
) -> None:
    """Per-script ``install`` commands win; ``cmakeInstall`` is the fallback."""
    only_wrapper = run_of(
        command("install:0", "cmakeInstall", session="install", start=5, duration=30)
    )
    with built(tmp_path / "wrapper", only_wrapper) as conn:
        assert _commands(conn) == {"install": ("install:0",)}
    both = run_of(
        command("install:0", "cmakeInstall", session="install", start=0, duration=40),
        command("install:1", "install", session="install", start=5),
        command("install:2", "install", session="install", start=10),
    )
    with built(tmp_path / "both", both) as conn:
        assert _commands(conn) == {"install": ("install:1", "install:2")}
        assert _actions(conn)["install"][0] == "install"
        assert rows(conn, "SELECT action_id FROM commands WHERE key = 'install:0'") == [(None,)]


def test_an_install_script_of_the_build_leaves_the_wrapper_of_a_later_install(
    tmp_path: Path,
) -> None:
    run = run_of(
        command("build:0", "install"),
        command("install:0", "cmakeInstall", session="install", start=10),
    )
    with built(tmp_path, run) as conn:
        assert _commands(conn) == {"install": ("build:0",), "install@install": ("install:0",)}


def test_a_target_the_run_does_not_know_falls_back_to_its_name_with_a_warning(
    tmp_path: Path,
) -> None:
    """Without a target graph the keys still exist, and the warning is given once."""
    run = run_of(
        command("build:1", "compile", target="ghost", source="g.c"),
        command("build:2", "compile", target="ghost", source="h.c"),
        command("build:3", "link", target="ghost"),
    )
    with built(tmp_path, run) as conn:
        assert set(_actions(conn)) == {
            "compile:ghost:source:g.c",
            "compile:ghost:source:h.c",
            "link:ghost",
        }
        [ghost] = [w for w in _warnings(conn) if "ghost" in w]
        assert "target ghost is not in the run's target graph" in ghost


def test_commands_that_cannot_be_grouped_are_named_in_warnings(tmp_path: Path) -> None:
    """A compile with no source and a test with no name warn; the rest goes on."""
    run = run_of(
        command("build:1", "compile", target="a"),
        command("build:2", "link", target="a"),
        command("test:1", "test", session="test"),
        targets=[LIB],
    )
    with built(tmp_path, run) as conn:
        assert set(_actions(conn)) == {"link:a::@1"}
        compile_, test = _warnings(conn)
        assert "build:1: a compile without a target or source" in compile_
        assert "test:1: a test command without a test name" in test


def test_a_name_shared_by_two_targets_ties_no_commands(tmp_path: Path) -> None:
    """The snippet gives a name; with two targets of that name it cannot say which."""
    twin = target("a::@2", "a")
    run = run_of(command("build:1", "link", target="a"), targets=[LIB, twin])
    with built(tmp_path, run) as conn:
        assert set(_actions(conn)) == {"link:a"}
        (shared,) = _warnings(conn)
        assert "target name a belongs to several targets" in shared


def test_the_same_key_in_two_sessions_is_two_actions(tmp_path: Path) -> None:
    """The later session's key gets a suffix, and the graph step says so."""
    run = run_of(
        command("build:1", "custom", start=0, outputs=("g.c",)),
        command("test:1", "custom", session="test", start=100, outputs=("g.c",)),
    )
    with built(tmp_path, run) as conn:
        assert _actions(conn) == {
            "custom:build:g.c": ("custom", "build", "executed", None),
            "custom:build:g.c@test": ("custom", "test", "executed", None),
        }
        moved = "custom:build:g.c is in sessions build and test"
        assert any(moved in w for w in _warnings(conn))


def test_every_target_fact_is_a_node(tmp_path: Path) -> None:
    """Targets with no command, and imported ones, get a node too, so later steps can join."""
    other = target("b::@1", "b")
    imported = target("z::@1", "z", imported=True)
    run = run_of(
        command("build:1", "link", target="a"),
        targets=[LIB, other, imported],
        edges=[target_edge("links", "a::@1", "b::@1")],
    )
    with built(tmp_path, run) as conn:
        assert rows(
            conn,
            "SELECT n.key, f.fileapi_id FROM targets t JOIN nodes n ON n.id = t.node_id"
            " JOIN target_facts f ON f.id = t.target_fact_id ORDER BY n.key",
        ) == [("target:a::@1", "a::@1"), ("target:b::@1", "b::@1"), ("target:z::@1", "z::@1")]
