"""The facts of a run in the report database: every table filled, each fact once, nothing lost."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from longpole import records
from longpole.facts import UNKNOWN
from longpole.model import HostLoad, ProcessMetrics, SystemInfo
from longpole.paths import PathRoots
from longpole.run import Frame, Run, Source, TargetGraph
from longpole.store import Store
from tests.support.captures import (
    HOOKS,
    SYSTEM,
    IndexSpec,
    fake_tree,
    record_index,
    sample_pass,
    sample_steps,
)
from tests.support.database import report_db, rows
from tests.support.runs import (
    BUILD,
    build_file,
    listed_test,
    sample_run,
    source_file,
    target,
)
from tests.support.text import normalize

FACT_TABLES = (
    "root_spellings",
    "paths",
    "hosts",
    "sessions",
    "session_labels",
    "commands",
    "command_outputs",
    "command_metrics",
    "command_host_load",
    "command_extra",
    "backtraces",
    "frames",
    "target_facts",
    "target_labels",
    "target_sources",
    "target_artifacts",
    "target_edges",
    "tests",
    "test_args",
    "test_properties",
    "warnings",
)
"""Every table :func:`longpole.facts.write_facts` fills."""

OTHER_HOST = SystemInfo(
    os_name="Linux",
    os_version="6.8",
    hostname="ci",
    processor_name=None,
    logical_cpus=16,
    physical_cpus=8,
    total_memory_mib=65536,
)


def _rich_run() -> Run:
    """The sample chain run with every optional fact set somewhere.

    The compile ``build:2`` has metrics, host load and snippet fields of every
    sort; target ``a`` has labels, a source and a backtrace; the test has a
    command and properties; the build session has labels and a capture warning,
    the test session another host; the run has a warning of its own.
    """
    run = sample_run()
    commands = tuple(
        replace(
            c,
            metrics=ProcessMetrics(max_rss_kib=27216, user_time_us=10889, system_time_us=9964),
            host_load=HostLoad(
                memory_used_before_kib=27907856.0,
                memory_used_after_kib=27908112.5,
                load_average_before=None,
                load_average_after=3.6,
            ),
            stdout="warning: unused variable",
            stderr="",
            extra={
                "cmakeContent": "content/cmake-2026-12-01T00-00-00-0000.json",
                "traceFile": "trace/a.json",
                "targetLabels": ["core"],
                "futureField": {"depth": [1, 2]},
                "showOnly": False,
            },
        )
        if c.id == "build:2"
        else c
        for c in run.commands
    )
    a, *others = run.targets.nodes
    a = replace(
        a,
        labels=("core", "fast"),
        sources=(Source(path=build_file("gen_a.c"), generated=True, language="C"),),
        defined_at=(
            Frame(file=source_file("lib/CMakeLists.txt"), line=3, command="add_library"),
            Frame(file=source_file("CMakeLists.txt"), line=7, command="add_subdirectory"),
        ),
    )
    (listed,) = run.tests
    listed = replace(
        listed,
        config="Debug",
        argv=("/b/c", "--fast"),
        program=build_file("c"),
        working_dir=BUILD,
        properties={"TIMEOUT": 60, "LABELS": ["unit"]},
    )
    configure, build, test = run.sessions
    sessions = (
        configure,
        replace(build, labels=("sha:abc", "ci"), warnings=("tests not listed: no ctest",)),
        replace(test, host=OTHER_HOST),
    )
    return replace(
        run,
        sessions=sessions,
        commands=commands,
        targets=TargetGraph(nodes=(a, *others), edges=run.targets.edges),
        tests=(listed,),
        warnings=("the trace file trace/b.json is not in the store",),
    )


@pytest.fixture
def store_run(tmp_path: Path) -> Run:
    """The run of a sample pass, configure and build, stored with two labels."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "build", kinds=("configure", "build"), labels=("sha:abc", "ci"))
    return records.load(store, store.find_build("latest"))


def test_every_fact_table_gets_rows_and_every_reference_holds(tmp_path: Path) -> None:
    """No fact table stays empty, and every foreign key finds its row."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        empty = [t for t in FACT_TABLES if rows(conn, f"SELECT COUNT(*) FROM {t}") == [(0,)]]
        assert empty == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_commands_join_their_session_and_working_directory(tmp_path: Path) -> None:
    """Each command finds its session by kind and its working directory among the paths."""
    run = _rich_run()
    with closing(report_db(tmp_path, run)) as conn:
        joined = rows(
            conn,
            "SELECT c.key, s.kind, p.root, p.path FROM commands c"
            " JOIN sessions s ON s.id = c.session_id"
            " JOIN paths p ON p.id = c.working_dir_path_id ORDER BY c.id",
        )
    assert joined == [(c.id, c.session, "build", ".") for c in run.commands]


def test_a_path_is_written_once_whoever_names_it(tmp_path: Path) -> None:
    """The build directory is the working directory of every command and one row of paths."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        assert rows(conn, "SELECT COUNT(*) FROM paths WHERE root = 'build' AND path = '.'") == [
            (1,)
        ]
        assert rows(conn, "SELECT COUNT(*) FROM paths") == rows(
            conn, "SELECT COUNT(DISTINCT root || ':' || path) FROM paths"
        )


def test_the_outputs_keep_their_sizes(tmp_path: Path, store_run: Run) -> None:
    """Every output of the sample build is a path with the size its snippet gave."""
    with closing(report_db(tmp_path, store_run)) as conn:
        sizes = rows(
            conn,
            "SELECT c.key, c.role, p.root, p.path, o.size_bytes FROM command_outputs o"
            " JOIN commands c ON c.id = o.command_id JOIN paths p ON p.id = o.path_id"
            " ORDER BY c.id, o.position",
        )
    assert sizes == [
        ("build:1", "compile", "build", "CMakeFiles/a.dir/gen_a.c.o", 552),
        ("build:2", "link", "build", "liba.dylib", 33336),
        ("build:3", "compile", "build", "CMakeFiles/b.dir/gen_b.c.o", 553),
        ("build:4", "link", "build", "libb.dylib", 33336),
        ("build:5", "compile", "build", "CMakeFiles/c.dir/gen_c.c.o", 554),
        ("build:6", "link", "build", "libc.dylib", 33336),
    ]


def test_metrics_and_host_load_go_with_their_command(tmp_path: Path, store_run: Run) -> None:
    """Compiles and links have metrics; the configure and compiles have host load."""
    with closing(report_db(tmp_path, store_run)) as conn:
        metrics = rows(
            conn,
            "SELECT c.key, m.max_rss_kib, m.user_time_us, m.system_time_us"
            " FROM command_metrics m JOIN commands c ON c.id = m.command_id ORDER BY c.id",
        )
        load = rows(
            conn,
            "SELECT c.key, l.memory_used_before_kib, l.memory_used_after_kib,"
            " l.load_average_before, l.load_average_after"
            " FROM command_host_load l JOIN commands c ON c.id = l.command_id ORDER BY c.id",
        )
    assert metrics == [(f"build:{n}", 27216, 10889, 9964) for n in range(1, 7)]
    sampled = (27907856.0, 27908112.0, 3.5, 3.6)
    assert load == [(key, *sampled) for key in ("configure:0", "build:1", "build:3", "build:5")]


def test_an_idle_load_average_stays_null(tmp_path: Path) -> None:
    """A load average CMake wrote as null is NULL, next to the measured one."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        load = rows(
            conn,
            "SELECT memory_used_after_kib, load_average_before, load_average_after"
            " FROM command_host_load",
        )
    assert load == [(27908112.5, None, 3.6)]


def test_unknown_snippet_fields_are_kept_as_json(tmp_path: Path, store_run: Run) -> None:
    """A field of a newer CMake is in command_extra; the fields naming store files are not."""
    with closing(report_db(tmp_path, store_run)) as conn:
        extra = rows(
            conn,
            "SELECT c.key, e.name, e.value_json FROM command_extra e"
            " JOIN commands c ON c.id = e.command_id",
        )
    assert extra == [("build:5", "futureField", "2")]


def test_output_goes_to_columns_and_the_rest_of_extra_to_json(tmp_path: Path) -> None:
    """Stdout and stderr are columns, an object stays one JSON value, store pointers are gone."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        output = rows(conn, "SELECT stdout, stderr FROM commands WHERE key = 'build:2'")
        extra = rows(conn, "SELECT name, value_json FROM command_extra ORDER BY name")
        depth = rows(
            conn,
            "SELECT json_extract(value_json, '$.depth[1]') FROM command_extra"
            " WHERE name = 'futureField'",
        )
    assert output == [("warning: unused variable", "")]
    assert [(name, json.loads(str(value))) for name, value in extra] == [
        ("futureField", {"depth": [1, 2]}),
        ("showOnly", False),
    ]
    assert depth == [(2,)]


def test_a_null_output_is_no_extra_field(tmp_path: Path) -> None:
    store = Store(tmp_path / "store")
    tree = fake_tree(tmp_path / "build")
    first, *others = sample_steps("build", tree)
    silent = replace(first, extra={"stdout": None, "stderr": None})
    record_index(store, tree, IndexSpec(hook=HOOKS["build"], steps=(silent, *others)))
    run = records.load(store, store.find_build("latest"))
    with closing(report_db(tmp_path, run)) as conn:
        output = rows(conn, "SELECT stdout, stderr FROM commands WHERE key = 'build:0'")
        extra = rows(conn, "SELECT name FROM command_extra")
    assert output == [(None, None)]
    assert extra == [("futureField",)]


def test_capture_warnings_name_their_session_and_store_warnings_none(
    tmp_path: Path, store_run: Run
) -> None:
    """What capture noted stays with the operation it noted it for."""
    with closing(report_db(tmp_path, store_run)) as conn:
        warnings = rows(
            conn,
            "SELECT w.source, s.operation, w.text FROM warnings w"
            " LEFT JOIN sessions s ON s.id = w.session_id ORDER BY w.id",
        )
    assert [(source, operation) for source, operation, _ in warnings] == [
        ("capture", session.operation) for session in store_run.sessions
    ]
    assert all("tests not listed" in normalize(str(text)) for _, _, text in warnings)


def test_the_warnings_of_reading_the_store_have_no_session(tmp_path: Path) -> None:
    """Capture warnings come first, with their session, then those of the run, without one."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        warnings = rows(
            conn,
            "SELECT w.source, s.kind, w.text FROM warnings w"
            " LEFT JOIN sessions s ON s.id = w.session_id ORDER BY w.id",
        )
    assert warnings == [
        ("capture", "build", "tests not listed: no ctest"),
        ("store", None, "the trace file trace/b.json is not in the store"),
    ]


def test_labels_stay_with_each_session_in_order(tmp_path: Path, store_run: Run) -> None:
    """Every stored operation keeps the labels it was stored with."""
    with closing(report_db(tmp_path, store_run)) as conn:
        labels = rows(
            conn,
            "SELECT s.kind, l.position, l.label FROM session_labels l"
            " JOIN sessions s ON s.id = l.session_id ORDER BY s.id, l.position",
        )
    assert labels == [
        ("configure", 0, "sha:abc"),
        ("configure", 1, "ci"),
        ("build", 0, "sha:abc"),
        ("build", 1, "ci"),
    ]


def test_one_host_row_for_sessions_on_the_same_machine(tmp_path: Path, store_run: Run) -> None:
    """Both sample sessions name one host, with every field of its description."""
    with closing(report_db(tmp_path, store_run)) as conn:
        hosts = rows(
            conn,
            "SELECT os_name, os_version, hostname, processor_name, logical_cpus,"
            " physical_cpus, total_memory_mib FROM hosts",
        )
        sessions = rows(conn, "SELECT DISTINCT host_id FROM sessions")
    assert hosts == [
        (
            SYSTEM["OSName"],
            SYSTEM["OSVersion"],
            SYSTEM["hostname"],
            SYSTEM["processorName"],
            SYSTEM["numberOfLogicalCPU"],
            SYSTEM["numberOfPhysicalCPU"],
            SYSTEM["totalPhysicalMemory"],
        )
    ]
    assert sessions == [(1,)]


def test_another_machine_is_another_host(tmp_path: Path) -> None:
    """The test session ran elsewhere; the configure and build share the first host."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        hosts = rows(
            conn,
            "SELECT s.kind, h.hostname, h.logical_cpus FROM sessions s"
            " JOIN hosts h ON h.id = s.host_id ORDER BY s.id",
        )
        count = rows(conn, "SELECT COUNT(*) FROM hosts")
    assert hosts == [("configure", None, 8), ("build", None, 8), ("test", "ci", 16)]
    assert count == [(2,)]


def test_root_spellings_are_numbered_in_their_order(tmp_path: Path) -> None:
    run = replace(
        _rich_run(),
        roots=PathRoots(source=("/s", "/home/u/s"), build=("/b", "/home/u/s/build")),
    )
    with closing(report_db(tmp_path, run)) as conn:
        spellings = rows(
            conn, "SELECT root, position, spelling FROM root_spellings ORDER BY root, position"
        )
    assert spellings == [
        ("build", 0, "/b"),
        ("build", 1, "/home/u/s/build"),
        ("source", 0, "/s"),
        ("source", 1, "/home/u/s"),
    ]


def test_the_build_of_a_stored_pass_heads_the_report(tmp_path: Path, store_run: Run) -> None:
    """Meta names the build, its key and the tree's CMake; the build root is the tree."""
    with closing(report_db(tmp_path, store_run)) as conn:
        meta = rows(conn, "SELECT build, key, cmake_version, generator FROM meta")
        build = rows(
            conn, "SELECT spelling FROM root_spellings WHERE root = 'build' AND position = 0"
        )
    assert meta == [(store_run.header.build, store_run.header.key, "4.5.0", "Ninja")]
    assert store_run.header.tree is not None
    assert build == [(store_run.header.tree.build_dir,)]


def test_targets_keep_their_lists_and_backtraces(tmp_path: Path) -> None:
    """Labels, sources and the add_library call of target a, innermost frame first."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        labels = rows(
            conn,
            "SELECT l.label FROM target_labels l JOIN target_facts t ON t.id = l.target_fact_id"
            " WHERE t.name = 'a' ORDER BY l.position",
        )
        sources = rows(
            conn,
            "SELECT p.path, s.generated, s.language FROM target_sources s"
            " JOIN paths p ON p.id = s.path_id",
        )
        frames = rows(
            conn,
            "SELECT p.path, f.line, f.command FROM target_facts t"
            " JOIN frames f ON f.backtrace_id = t.defined_at_backtrace_id"
            " JOIN paths p ON p.id = f.path_id WHERE t.name = 'a' ORDER BY f.position",
        )
    assert labels == [("core",), ("fast",)]
    assert sources == [("gen_a.c", 1, "C")]
    assert frames == [
        ("lib/CMakeLists.txt", 3, "add_library"),
        ("CMakeLists.txt", 7, "add_subdirectory"),
    ]


def test_target_edges_join_both_targets(tmp_path: Path) -> None:
    """Each edge of the chain names its two targets, and a links edge its call."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        edges = rows(
            conn,
            "SELECT e.kind, t.name, d.name, f.line FROM target_edges e"
            " JOIN target_facts t ON t.id = e.target_fact_id"
            " JOIN target_facts d ON d.id = e.dependency_fact_id"
            " LEFT JOIN frames f ON f.backtrace_id = e.backtrace_id ORDER BY e.id",
        )
    assert edges == [
        ("links", "b", "a", 40),
        ("depends", "b", "a", None),
        ("links", "c", "b", 41),
        ("depends", "c", "b", None),
        ("links", "c", "a", 42),
        ("depends", "c", "a", None),
    ]


def test_a_test_keeps_its_command_paths_and_properties(tmp_path: Path) -> None:
    """The listing's test with its words, program, directory and JSON properties."""
    with closing(report_db(tmp_path, _rich_run())) as conn:
        test = rows(
            conn,
            "SELECT t.name, t.config, p.path, w.path, f.line FROM tests t"
            " JOIN paths p ON p.id = t.program_path_id"
            " JOIN paths w ON w.id = t.working_dir_path_id"
            " JOIN frames f ON f.backtrace_id = t.defined_at_backtrace_id",
        )
        args = rows(conn, "SELECT arg FROM test_args ORDER BY position")
        properties = rows(conn, "SELECT name, value_json FROM test_properties ORDER BY name")
    assert test == [("t1", "Debug", "c", ".", 12)]
    assert args == [("/b/c",), ("--fast",)]
    assert properties == [("LABELS", '["unit"]'), ("TIMEOUT", "60")]


def test_tests_of_one_name_in_two_directories_are_both_kept(tmp_path: Path) -> None:
    """CMake refuses a test name twice only within one directory, so a listing may repeat it."""
    run = replace(
        _rich_run(), tests=(listed_test("check", "a/check"), listed_test("check", "b/check"))
    )
    with closing(report_db(tmp_path, run)) as conn:
        tests = rows(
            conn,
            "SELECT t.name, p.path FROM tests t JOIN paths p ON p.id = t.program_path_id"
            " ORDER BY t.id",
        )
    assert tests == [("check", "a/check"), ("check", "b/check")]


@pytest.mark.parametrize("cores", [0, -1])
def test_a_core_count_below_one_is_written_as_none(tmp_path: Path, cores: int) -> None:
    """CMake gives 0 on some hosts; the report keeps the host with the count unknown."""
    odd = replace(OTHER_HOST, logical_cpus=cores, physical_cpus=cores)
    configure, build, test = _rich_run().sessions
    run = replace(_rich_run(), sessions=(configure, build, replace(test, host=odd)))
    with closing(report_db(tmp_path, run)) as conn:
        hosts = rows(
            conn,
            "SELECT h.hostname, h.logical_cpus, h.physical_cpus FROM sessions s"
            " JOIN hosts h ON h.id = s.host_id WHERE s.kind = 'test'",
        )
    assert hosts == [("ci", None, None)]


def test_a_target_type_of_a_newer_cmake_is_added_and_named_in_a_warning(tmp_path: Path) -> None:
    base = _rich_run()
    run = replace(
        base,
        sessions=base.sessions[1:2],
        commands=(),
        targets=TargetGraph(nodes=(target("m::@1", "m", type_="SWIFT_MODULE"),)),
        tests=(),
        warnings=(),
    )
    with closing(report_db(tmp_path, run)) as conn:
        types = rows(conn, "SELECT description FROM target_types WHERE name = 'SWIFT_MODULE'")
        type_ = rows(conn, "SELECT type FROM target_facts")
        warnings = rows(conn, "SELECT source, text FROM warnings WHERE source = 'store'")
    assert types == [(UNKNOWN,)]
    assert type_ == [("SWIFT_MODULE",)]
    [(source, text)] = warnings
    assert source == "store"
    assert "target type SWIFT_MODULE is not known to this longpole" in normalize(str(text))
