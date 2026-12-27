"""``longpole report`` builds the report database of a build in the store and prints its path."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from longpole import database
from longpole.cli import main
from longpole.core import schedule
from longpole.database import Connection, Value
from longpole.paths import RootedPath
from longpole.pipeline import write_report
from longpole.plugins.api import EnrichContext
from longpole.store import Store
from tests.support.captures import START_MS, sample_pass
from tests.support.cmake import CMakeProject, recording_options
from tests.support.database import rows, with_sessions
from tests.support.plugins import Probe, install_plugin
from tests.support.runs import command, run_of
from tests.support.text import normalize


def _store(tmp_path: Path, kinds: tuple[str, ...] = ("configure", "build", "test")) -> Store:
    """A store with the sample pass of a tree at ``tmp_path/src/build``."""
    store = Store(tmp_path / "store")
    sample_pass(store, tmp_path / "src" / "build", kinds=kinds)
    return store


def _report(capsys: pytest.CaptureFixture[str], store: Path, *args: str) -> tuple[int, str, str]:
    code = main(["report", str(store), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@contextmanager
def _opened(path: Path) -> Generator[Connection]:
    with closing(database.open_read_only(path)) as conn:
        yield conn


def _one(path: Path, sql: str) -> tuple[Value, ...]:
    with _opened(path) as conn:
        (found,) = rows(conn, sql)
    return found


def _leftovers(directory: Path) -> list[str]:
    """Names of temporary files the report left behind in ``directory``."""
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def test_the_report_is_written_where_asked_and_its_path_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """By default ./report.db; stdout is the path alone."""
    store = _store(tmp_path)
    build = store.find_build("latest")
    assert build is not None
    monkeypatch.chdir(tmp_path)
    code, out, _ = _report(capsys, store.root)
    assert (code, out) == (0, "report.db\n")
    assert _one(tmp_path / "report.db", "SELECT build, key FROM meta") == (
        build.name,
        build.key,
    )
    assert _leftovers(tmp_path) == []


def test_an_existing_report_is_replaced_and_a_missing_directory_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file at --output is written over whole; nothing else is left in its directory."""
    store = _store(tmp_path)
    path = tmp_path / "out" / "nested" / "r.db"
    assert _report(capsys, store.root, "--output", str(path))[0] == 0
    path.write_text("not a report", encoding="utf-8")
    code, out, _ = _report(capsys, store.root, "--output", str(path))
    assert (code, out) == (0, f"{path}\n")
    assert _one(path, "SELECT COUNT(*) FROM sessions") == (3,)
    assert sorted(p.name for p in path.parent.iterdir()) == ["r.db"]


def test_build_picks_the_older_build_with_its_own_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """latest~1 and a prefix name the older build; each report has the test run of its build."""
    store = Store(tmp_path / "store")
    older = sample_pass(store, tmp_path / "src" / "build")
    newer = sample_pass(
        store, tmp_path / "src" / "build", kinds=("build", "test"), start_ms=START_MS + 60_000
    )
    path = tmp_path / "report.db"
    older_name = older["build"].rsplit("/", 1)[1]
    test_run = "SELECT m.build, s.operation FROM meta m, sessions s WHERE s.kind = 'test'"
    for ref in ("latest~1", older_name[:-2]):
        assert _report(capsys, store.root, "--build", ref, "--output", str(path))[0] == 0
        assert _one(path, test_run) == (older_name, older["test"])
    assert _report(capsys, store.root, "--output", str(path))[0] == 0
    assert _one(path, test_run) == (newer["build"].rsplit("/", 1)[1], newer["test"])


def test_a_corrupt_snippet_fails_the_command_and_names_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The store is broken and must be fixed or pruned; no report is written."""
    store = _store(tmp_path)
    build = store.find_build("latest")
    assert build is not None
    victim = build.snippet_paths()[1]
    victim.write_text("{broken", encoding="utf-8")
    path = tmp_path / "report.db"
    code, out, err = _report(capsys, store.root, "--output", str(path))
    assert code == 1 and not out
    assert f"snippet file {victim}" in normalize(err)
    assert not path.exists() and _leftovers(tmp_path) == []


def test_an_empty_store_gets_a_report_without_a_build_that_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 0: a CI job that recorded nothing still gets a report, with a store warning."""
    store = tmp_path / "store"
    path = tmp_path / "report.db"
    code, out, err = _report(capsys, store, "--output", str(path))
    assert (code, out) == (0, f"{path}\n")
    assert _one(path, "SELECT build, key FROM meta") == (None, None)
    with _opened(path) as conn:
        warnings = rows(conn, "SELECT source, text FROM warnings")
        assert rows(conn, "SELECT COUNT(*) FROM nodes") == [(0,)]
    assert warnings == [("store", f"no build recorded in {store}")]
    assert f"no build recorded in {store}" in normalize(err)


def test_a_file_passed_as_the_store_is_refused_and_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An earlier report given as the store must not be replaced by an empty one."""
    path = tmp_path / "report.db"
    assert _report(capsys, _store(tmp_path).root, "--output", str(path))[0] == 0
    before = path.read_bytes()
    code, out, err = _report(capsys, path, "--output", str(path))
    assert code == 1 and not out and err
    assert path.read_bytes() == before and _leftovers(tmp_path) == []


def test_a_store_with_no_build_but_a_configure_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The callback ran, so the warning tells the case apart from a store that stayed empty."""
    store = _store(tmp_path, kinds=("configure", "test"))
    path = tmp_path / "report.db"
    code, _, err = _report(capsys, store.root, "--output", str(path))
    assert code == 0
    (text,) = _one(path, "SELECT text FROM warnings WHERE source = 'store'")
    assert "it holds other operations" in normalize(str(text))
    assert "it holds other operations" in normalize(err)


def test_a_build_without_its_configure_gets_a_warning_and_no_targets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cause is named; the commands are there, the targets are not."""
    store = _store(tmp_path, kinds=("build",))
    path = tmp_path / "report.db"
    assert _report(capsys, store.root, "--output", str(path))[0] == 0
    with _opened(path) as conn:
        warnings = [str(text) for (text,) in rows(conn, "SELECT text FROM warnings")]
        counts = rows(
            conn,
            "SELECT (SELECT COUNT(*) FROM target_facts), (SELECT COUNT(*) FROM targets),"
            " (SELECT COUNT(*) FROM actions)",
        )
    assert any("not recorded: reconfigure once" in normalize(w) for w in warnings)
    ((facts, targets, actions),) = counts
    assert (facts, targets) == (0, 0)
    assert isinstance(actions, int) and actions > 0


def test_an_unknown_build_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A reference that names no build is a one-line error, and nothing is written."""
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, _, err = _report(capsys, store.root, "--build", "label:nope", "--output", str(path))
    assert code == 1 and "no build labelled 'nope'" in normalize(err)
    code, _, err = _report(capsys, tmp_path / "empty", "--build", "latest~1")
    assert code == 1 and "the store has only 0 build(s)" in normalize(err)
    assert not path.exists()


def test_a_failed_core_step_leaves_no_report_and_keeps_the_old_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error of the core is a bug of longpole: the command fails and writes no report."""

    def boom(conn: Connection) -> None:
        raise RuntimeError("no schedule")

    monkeypatch.setattr(schedule, "add_waits", boom)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, out, err = _report(capsys, store.root, "--output", str(path))
    assert code == 1 and not out
    assert normalize(err).endswith("ERROR: no schedule")
    assert not path.exists() and _leftovers(tmp_path) == []
    path.write_text("an older report", encoding="utf-8")
    assert _report(capsys, store.root, "--output", str(path))[0] == 1
    assert path.read_text(encoding="utf-8") == "an older report"
    assert _leftovers(tmp_path) == []


_PROBE = """
from longpole.paths import RootedPath
from longpole.plugins.api import Reason

class Probe:
    id = "acme.probe"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        [(action, command)] = ctx.rows(
            "SELECT a.node_id, MIN(c.key) FROM actions a JOIN commands c"
            " ON c.action_id = a.node_id WHERE a.kind = 'compile'"
            " GROUP BY a.node_id ORDER BY a.node_id LIMIT 1"
        )
        header = ctx.file(RootedPath(root="build", path="acme.h"))
        why = Reason(text="the compile read the header", facts=(f"command:{command}",))
        ctx.add_edge("reads", header, action, origin="matched", kind="discovered", reason=why)
        ctx.set_node_ext(action, {"seen": True})
        return (f"saw {ctx.rows('SELECT data FROM ext')}",)

PLUGIN = Probe()
"""

_BOOM = """
from longpole.paths import RootedPath

class Boom:
    id = "acme.boom"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        ctx.file(RootedPath(root="build", path="acme.h"))
        raise RuntimeError("boom")

PLUGIN = Boom()
"""

_SLOPPY = """
from longpole.paths import RootedPath

class Sloppy:
    id = "acme.sloppy"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        ctx.file(RootedPath(root="build", path="acme.h"))
        return "done"

PLUGIN = Sloppy()
"""

_BLANK = """
from longpole.paths import RootedPath

class Blank:
    id = "acme.blank"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        ctx.file(RootedPath(root="build", path="acme.h"))
        return ("",)

PLUGIN = Blank()
"""

_EXITS = """
from longpole.paths import RootedPath

class Exits:
    id = "acme.exits"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        ctx.file(RootedPath(root="build", path="acme.h"))
        raise SystemExit(3)

PLUGIN = Exits()
"""

_LOUD = """
class Loud:
    id = "acme.loud"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        raise RuntimeError("enrich ran")

PLUGIN = Loud()
"""


def test_a_plugin_adds_to_the_graph_and_a_failed_one_leaves_only_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin that raises, exits or returns bad warnings is rolled back whole and named."""
    site = tmp_path / "site"
    for plugin_id, source in (
        ("acme.probe", _PROBE),
        ("acme.blank", _BLANK),
        ("acme.boom", _BOOM),
        ("acme.exits", _EXITS),
        ("acme.sloppy", _SLOPPY),
    ):
        install_plugin(site, monkeypatch, plugin_id=plugin_id, source=source)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, out, err = _report(
        capsys,
        store.root,
        "--plugin=acme.probe",
        "--plugin=acme.blank",
        "--plugin=acme.boom",
        "--plugin=acme.exits",
        "--plugin=acme.sloppy",
        "--output",
        str(path),
    )
    assert (code, out) == (1, f"{path}\n")
    err = normalize(err)
    assert "ERROR: acme.blank failed: TypeError: enrich hook returned tuple" in err
    assert "ERROR: acme.boom failed: RuntimeError: boom" in err
    assert "ERROR: acme.exits failed: SystemExit: 3" in err
    assert "ERROR: acme.sloppy failed: TypeError: enrich hook returned str" in err
    with _opened(path) as conn:
        plugins = rows(conn, "SELECT name, status, message FROM plugins ORDER BY id")
        files = rows(
            conn,
            "SELECT n.key, p.name FROM nodes n JOIN plugins p ON p.id = n.plugin_id",
        )
        reads = rows(
            conn,
            "SELECT p.name, f.fact_type FROM edges e JOIN plugins p ON p.id = e.plugin_id"
            " JOIN edge_facts f ON f.edge_id = e.id",
        )
        ext = rows(conn, "SELECT data FROM ext")
    not_warnings = "not a tuple of non-empty strings"
    assert plugins == [
        ("acme.blank", "failed", f"TypeError: enrich hook returned tuple, {not_warnings}"),
        ("acme.boom", "failed", "RuntimeError: boom"),
        ("acme.exits", "failed", "SystemExit: 3"),
        ("acme.probe", "ok", None),
        ("acme.sloppy", "failed", f"TypeError: enrich hook returned str, {not_warnings}"),
    ]
    assert files == [("file:build:acme.h", "acme.probe")]
    assert reads == [("acme.probe", "command")]
    assert ext == [('{"seen": true}',)]


def test_a_file_node_of_a_failed_plugin_is_made_again_by_the_next_one(tmp_path: Path) -> None:
    """The rollback takes the node away, so the next plugin that asks for the path makes it."""
    header = RootedPath(root="build", path="new.h")

    def fails(ctx: EnrichContext) -> None:
        ctx.file(header)
        raise RuntimeError("after the file")

    def keeps(ctx: EnrichContext) -> None:
        ctx.file(header)

    run = run_of(command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)))
    path = tmp_path / "report.db"
    write_report(with_sessions(run), [Probe("acme.a", fails), Probe("acme.b", keeps)], path)
    with _opened(path) as conn:
        found = rows(
            conn,
            "SELECT p.name FROM nodes n JOIN plugins p ON p.id = n.plugin_id"
            " WHERE n.key = 'file:build:new.h'",
        )
    assert found == [("acme.b",)]


def test_a_warning_that_cannot_be_stored_fails_only_its_plugin(tmp_path: Path) -> None:
    def surrogate(ctx: EnrichContext) -> tuple[str, ...]:
        ctx.file(RootedPath(root="build", path="new.h"))
        return ("stored first", "no such file: \udcff.h")

    run = run_of(command("build:1", "compile", target="a", source="a.c", outputs=("a.o",)))
    path = tmp_path / "report.db"
    failures = write_report(with_sessions(run), [Probe("acme.a", surrogate)], path)
    assert failures["acme.a"].startswith("UnicodeEncodeError: ")
    assert _one(path, "SELECT status FROM plugins") == ("failed",)
    assert _one(
        path,
        "SELECT (SELECT COUNT(*) FROM warnings WHERE source = 'plugin'),"
        " (SELECT COUNT(*) FROM nodes WHERE key = 'file:build:new.h')",
    ) == (0, 0)


def test_a_chosen_plugin_without_an_enrich_method_stops_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A plugin that cannot run is refused before anything is written, like a broken one."""
    site = tmp_path / "site"
    install_plugin(site, monkeypatch, plugin_id="acme.probe", source=_PROBE)
    bare = "class Bare:\n    id = 'acme.bare'\n    version = '1.0'\n    api_version = 1\n"
    install_plugin(site, monkeypatch, plugin_id="acme.bare", source=bare + "PLUGIN = Bare()\n")
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, out, err = _report(
        capsys,
        store.root,
        "--plugin=acme.probe",
        "--plugin=acme.bare",
        "--output",
        str(path),
    )
    assert (code, out) == (1, "")
    assert "plugin acme.bare has no enrich method" in normalize(err)
    assert not path.exists()


def test_plugin_warnings_are_warnings_of_the_report_with_their_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A warning a hook returns has the source plugin and points at the plugin's row."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=_PROBE)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, _, err = _report(capsys, store.root, "--plugin=acme.probe", "--output", str(path))
    assert code == 0
    found = _one(
        path,
        "SELECT w.source, p.name, w.text FROM warnings w JOIN plugins p ON p.id = w.plugin_id",
    )
    assert found == ("plugin", "acme.probe", """saw [('{"seen": true}',)]""")
    assert "acme.probe: saw" in normalize(err)


_CAREFUL = """
from longpole.errors import PluginError
from longpole.paths import RootedPath
from longpole.plugins.api import Reason

class Careful:
    id = "acme.careful"
    version = "1.0"
    api_version = 1

    def enrich(self, ctx):
        kept = ctx.file(RootedPath(root="build", path="acme.h"))
        why = Reason(text="a guess", facts=("command:build:0",))
        [(action,)] = ctx.rows("SELECT MIN(node_id) FROM actions")
        try:
            ctx.add_edge("reads", kept, action, origin="matched", reason=why, kind="guessed")
        except PluginError as exc:
            return (str(exc),)
        return ()

PLUGIN = Careful()
"""


def test_a_plugin_that_catches_a_refused_write_keeps_its_other_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refused call leaves none of its rows; the plugin goes on, and returning makes it ok."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.careful", source=_CAREFUL)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, _, _ = _report(capsys, store.root, "--plugin=acme.careful", "--output", str(path))
    assert code == 0
    with _opened(path) as conn:
        status = rows(conn, "SELECT status, message FROM plugins")
        kept = rows(conn, "SELECT key FROM nodes WHERE plugin_id IS NOT NULL")
        edges = rows(conn, "SELECT id FROM edges WHERE plugin_id IS NOT NULL")
        warnings = [
            normalize(str(text))
            for (text,) in rows(
                conn, "SELECT text FROM warnings WHERE source = 'plugin' ORDER BY id"
            )
        ]
    assert status == [("ok", None)]
    assert kept == [("file:build:acme.h",)]
    assert edges == []
    assert len(warnings) == 1
    assert "add_edge('reads'" in warnings[0] and "FOREIGN KEY constraint failed" in warnings[0]


def test_the_core_needs_no_plugin_and_none_runs_unless_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No plugin is chosen by default: an installed plugin waits to be chosen, the core runs whole.

    The installed plugin fails, so had it run, the exit code would be 1.
    """
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.loud", source=_LOUD)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, _, err = _report(capsys, store.root, "--output", str(path))
    assert code == 0, err
    with _opened(path) as conn:
        assert rows(conn, "SELECT COUNT(*) FROM plugins") == [(0,)]
        edge_types = rows(conn, "SELECT DISTINCT type FROM edges ORDER BY type")
    assert ("waited_for",) in edge_types and ("reads",) in edge_types


def test_an_unknown_plugin_id_stops_report_before_it_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A typo is an error that lists the installed plugins, not a report without the plugin."""
    path = tmp_path / "report.db"
    store = _store(tmp_path)
    code, out, err = _report(capsys, store.root, "--plugin", "clnag", "--output", str(path))
    assert (code, out, path.exists()) == (1, "", False)
    assert "--plugin clnag: not an installed plugin; installed: clang" in normalize(err)


def test_clang_runs_in_report_and_says_how_to_get_traces(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The sample pass has no compile traces, so clang ends ok with its hint."""
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    code, _, err = _report(capsys, store.root, "--plugin", "clang", "--output", str(path))
    assert code == 0, err
    assert "clang: no compile traces: pass -ftime-trace to Clang" in normalize(err)
    assert _one(path, "SELECT status, message FROM plugins WHERE name = 'clang'") == ("ok", None)


_BROKEN_RULES = {
    "a node without exactly one subtype row": """
        SELECT n.key FROM nodes n
        WHERE (SELECT COUNT(*) FROM actions WHERE node_id = n.id)
            + (SELECT COUNT(*) FROM files WHERE node_id = n.id)
            + (SELECT COUNT(*) FROM targets WHERE node_id = n.id) <> 1
    """,
    "a reads edge without a kind": """
        SELECT e.id FROM edges e LEFT JOIN edge_reads r ON r.edge_id = e.id
        WHERE e.type = 'reads' AND r.edge_id IS NULL
    """,
    "a waited_for edge without a cause": """
        SELECT e.id FROM edges e LEFT JOIN edge_waits w ON w.edge_id = e.id
        WHERE e.type = 'waited_for' AND w.edge_id IS NULL
    """,
    "an edge without a fact": """
        SELECT e.id FROM edges e WHERE NOT EXISTS (SELECT 1 FROM edge_facts WHERE edge_id = e.id)
    """,
    "an action without a command": """
        SELECT a.node_id FROM actions a
        WHERE NOT EXISTS (SELECT 1 FROM commands WHERE action_id = a.node_id)
    """,
}
"""Rules the schema cannot state and the writers keep; each query finds what breaks one."""


def _broken_rules(path: Path) -> dict[str, list[tuple[Value, ...]]]:
    with _opened(path) as conn:
        found = {rule: rows(conn, sql) for rule, sql in _BROKEN_RULES.items()}
    return {rule: hits for rule, hits in found.items() if hits}


def test_a_report_keeps_the_rules_its_writers_guarantee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The core, the schedule and a plugin wrote every kind of row the rules are about."""
    install_plugin(tmp_path / "site", monkeypatch, plugin_id="acme.probe", source=_PROBE)
    store = _store(tmp_path)
    path = tmp_path / "report.db"
    assert _report(capsys, store.root, "--plugin=acme.probe", "--output", str(path))[0] == 0
    with _opened(path) as conn:
        present = rows(
            conn,
            "SELECT (SELECT COUNT(DISTINCT type) FROM nodes),"
            " (SELECT COUNT(*) FROM edges WHERE type = 'reads'),"
            " (SELECT COUNT(*) FROM edges WHERE type = 'waited_for')",
        )
    ((node_types, reads, waits),) = present
    assert node_types == 3
    assert isinstance(reads, int) and reads > 0
    assert isinstance(waits, int) and waits > 0
    assert _broken_rules(path) == {}


_BUILD_SPANS = """
    SELECT a.node_id AS id, a.kind AS kind, MIN(c.start_ms) AS start_ms,
        MAX(c.start_ms + c.duration_ms) AS end_ms
    FROM actions a JOIN commands c ON c.action_id = a.node_id
    JOIN sessions s ON s.id = a.session_id
    WHERE s.kind = 'build' GROUP BY a.node_id
"""
"""The span of each action of the build session."""

_PEAK = f"""
    WITH span AS ({_BUILD_SPANS})
    SELECT MAX((SELECT COUNT(*) FROM span other
                WHERE other.start_ms <= one.start_ms AND one.start_ms < other.end_ms))
    FROM span one
"""
"""The most actions of the build that ran at one time."""

_CHAIN = f"""
    WITH RECURSIVE span AS ({_BUILD_SPANS}),
    chain (id, kind, start_ms, end_ms, depth) AS (
        SELECT id, kind, start_ms, end_ms, 0 FROM span
        WHERE end_ms = (SELECT MAX(end_ms) FROM span)
        UNION ALL
        SELECT w.id, w.kind, w.start_ms, w.end_ms, chain.depth + 1
        FROM chain JOIN span w ON w.id = (
            SELECT e.target_id FROM edges e JOIN span t ON t.id = e.target_id
            WHERE e.type = 'waited_for' AND e.source_id = chain.id
            ORDER BY t.end_ms DESC, t.id LIMIT 1
        )
    )
    SELECT kind, start_ms, end_ms FROM chain ORDER BY depth DESC
"""
"""From the action that ended last, each step back to the action it waited for that ended last."""


@pytest.mark.cmake
@pytest.mark.slow
def test_a_parallel_build_overlaps_its_generators_and_its_chain_is_short(
    tmp_path: Path, fanout: CMakeProject, capsys: pytest.CaptureFixture[str]
) -> None:
    """Eight independent sleeps under eight jobs overlap, so the chain is one sleep long.

    The e2e matrix builds on one job, so this is the only check that overlap
    reaches the report and its waits.
    """
    store = tmp_path / "store"
    fanout.configure(*recording_options(store))
    fanout.build("--parallel", "8")
    capsys.readouterr()
    path = tmp_path / "report.db"
    assert _report(capsys, store, "--output", str(path))[0] == 0
    assert _broken_rules(path) == {}
    with _opened(path) as conn:
        ((peak,),) = rows(conn, _PEAK)
        chain = rows(conn, _CHAIN)
        ((busy_ms,),) = rows(conn, f"SELECT SUM(end_ms - start_ms) FROM ({_BUILD_SPANS})")
    assert isinstance(peak, int) and peak >= 4
    assert [kind for kind, _, _ in chain] == ["custom", "compile", "link"]
    lengths = [int(str(end)) - int(str(start)) for _, start, end in chain]
    span_ms = int(str(chain[-1][2])) - int(str(chain[0][1]))
    assert isinstance(busy_ms, int) and sum(lengths) < busy_ms / 2
    # At least the longest generator's 0.8 s sleep; each wait may overlap by the 2 ms slack.
    assert 800 <= sum(lengths) <= span_ms + 2 * len(chain)


@pytest.mark.cmake
def test_tests_of_one_name_in_two_directories_keep_the_report(
    tmp_path: Path, cmake_binary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CMake allows ``add_test(NAME check ...)`` once per directory, and ctest runs both.

    The report keeps both tests of the listing, and the one action of their
    runs points at the first listed.
    """
    source = tmp_path / "source"
    for directory in ("a", "b"):
        (source / directory).mkdir(parents=True)
        (source / directory / "CMakeLists.txt").write_text(
            f"add_test(NAME check COMMAND ${{CMAKE_COMMAND}} -E echo {directory})\n"
        )
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 4.3)\nproject(twins NONE)\nenable_testing()\n"
        "add_subdirectory(a)\nadd_subdirectory(b)\n"
    )
    project = CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake_binary,
        generator="Ninja",
        capture_root=tmp_path / "capture",
    )
    store = tmp_path / "store"
    project.configure(*recording_options(store))
    project.build()
    assert project.run_ctest().returncode == 0
    capsys.readouterr()
    path = tmp_path / "report.db"
    assert _report(capsys, store, "--output", str(path))[0] == 0
    # The arguments tell the two apart: ctest 4.5.1 (2026-12-26) gives both backtraces the
    # file of the last directory.
    last_arg = (
        "SELECT ta.arg FROM test_args ta WHERE ta.test_id = t.id"
        " AND ta.position = (SELECT MAX(position) FROM test_args WHERE test_id = t.id)"
    )
    with _opened(path) as conn:
        listed = rows(conn, f"SELECT t.name, ({last_arg}) FROM tests t ORDER BY t.id")
        runs = rows(
            conn,
            f"SELECT n.key, ({last_arg}),"
            " (SELECT COUNT(*) FROM commands c WHERE c.action_id = a.node_id)"
            " FROM actions a JOIN nodes n ON n.id = a.node_id JOIN tests t ON t.id = a.test_id",
        )
    assert listed == [("check", "a"), ("check", "b")]
    assert runs == [("test:check", "a", 2)]
