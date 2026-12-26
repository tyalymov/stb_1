"""Reading ``case.toml`` files into e2e combinations."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import PROJECTS
from tests.e2e.cases import SHARED_QUERIES, CaseError, load_case, load_cases
from tests.support.text import normalize

MINIMAL = """
steps = ["configure", "build"]
[[run]]
cmake = "4.4.5"
generator = "Ninja"
compiler = "gcc-14"
report = "expected/report.json"
"""


def _write(projects: Path, project: str, text: str) -> Path:
    path = projects / project / "case.toml"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_minimal_case_is_one_combination(tmp_path: Path) -> None:
    """Defaults apply, the expected path is relative to the project, the id has every axis."""
    path = _write(tmp_path, "chain", MINIMAL)
    (combination,) = load_case(path)
    assert combination.id == "chain-cmake4.4.5-ninja-gcc14"
    assert (combination.cmake, combination.generator, combination.compiler) == (
        "4.4.5",
        "Ninja",
        "gcc-14",
    )
    assert combination.steps == ("configure", "build")
    assert combination.fails == frozenset()
    assert (combination.configure, combination.analyze, combination.sleep) == ((), (), {})
    assert (combination.build, combination.launcher) == ((), None)
    assert combination.report == tmp_path / "chain" / "expected" / "report.json"
    assert (combination.perfetto, combination.label) == (None, None)
    assert (combination.expected, combination.queries, combination.plugins) == (None, (), "")


def test_a_run_is_the_product_of_its_axes_and_fills_the_templates(tmp_path: Path) -> None:
    """Placeholders take the id form; a template without one is shared by the combinations."""
    path = _write(
        tmp_path,
        "chain",
        """
steps = ["configure", "build"]
configure = ["-DTOP=1"]
[sleep]
"a.c.o" = 100
[[run]]
cmake = ["4.3.6", "4.4.5"]
generator = ["Ninja", "Unix Makefiles"]
compiler = "clang-19"
report = "expected/cmake{cmake}-{generator}-{compiler}.json"
perfetto = "expected/chain.perfetto.json"
[[run]]
label = "clang-plugin"
cmake = "4.5.1"
generator = "Ninja"
compiler = "clang-19"
configure = ["-DCMAKE_C_FLAGS=-ftime-trace"]
analyze = ["--plugins", "clang"]
report = "expected/{label}.json"
""",
    )
    combinations = load_case(path)
    assert [c.id for c in combinations] == [
        "chain-cmake4.3.6-ninja-clang19",
        "chain-cmake4.3.6-unix-makefiles-clang19",
        "chain-cmake4.4.5-ninja-clang19",
        "chain-cmake4.4.5-unix-makefiles-clang19",
        "chain-cmake4.5.1-ninja-clang19-clang-plugin",
    ]
    expected = tmp_path / "chain" / "expected"
    assert combinations[1].report == expected / "cmake4.3.6-unix-makefiles-clang19.json"
    assert {c.perfetto for c in combinations[:4]} == {expected / "chain.perfetto.json"}
    assert combinations[0].configure == ("-DTOP=1",)
    assert combinations[0].sleep == {"a.c.o": 100}
    plugin = combinations[4]
    assert plugin.configure == ("-DCMAKE_C_FLAGS=-ftime-trace",)
    assert plugin.analyze == ("--plugins", "clang")
    assert plugin.report == expected / "clang-plugin.json"
    assert plugin.perfetto is None


def test_a_run_asks_its_queries_and_names_the_plugins_of_the_report(tmp_path: Path) -> None:
    """A project's own query wins over a shared one of the same name; a run may skip analyze."""
    path = _write(
        tmp_path,
        "chain",
        """
steps = ["configure", "build"]
queries = ["meta", "critical_path", "readers"]
[query.readers]
sql = "SELECT 1"
[query.meta]
sql = "SELECT generator FROM meta"
[[run]]
cmake = "4.4.5"
generator = "Ninja"
compiler = "clang-19"
plugins = "clang"
expected = "expected/{generator}.txt"
[[run]]
cmake = "4.5.1"
generator = "Ninja"
compiler = "clang-19"
queries = []
report = "expected/{cmake}.json"
""",
    )
    queried, analyzed = load_case(path)
    assert [query.name for query in queried.queries] == ["meta", "critical_path", "readers"]
    meta, critical_path, readers = (query.sql for query in queried.queries)
    assert (meta, readers) == ("SELECT generator FROM meta", "SELECT 1")
    assert critical_path == (SHARED_QUERIES / "critical_path.sql").read_text(encoding="utf-8")
    assert queried.expected == tmp_path / "chain" / "expected" / "ninja.txt"
    assert (queried.plugins, queried.report) == ("clang", None)
    assert (analyzed.queries, analyzed.expected, analyzed.plugins) == ((), None, "")
    assert analyzed.report == tmp_path / "chain" / "expected" / "4.5.1.json"


def test_a_run_names_the_steps_that_fail(tmp_path: Path) -> None:
    """``fails`` is a set of steps from ``steps``; the default is none."""
    path = _write(tmp_path, "broken", MINIMAL.replace("[[run]]", 'fails = ["build"]\n[[run]]'))
    (combination,) = load_case(path)
    assert combination.fails == {"build"}


def test_a_run_passes_build_arguments(tmp_path: Path) -> None:
    """``build`` holds extra ``cmake --build`` arguments, like ``configure`` for configure."""
    path = _write(tmp_path, "multi", MINIMAL + 'build = ["--config", "Release"]\n')
    (combination,) = load_case(path)
    assert combination.build == ("--config", "Release")


def test_a_run_names_a_second_launcher(tmp_path: Path) -> None:
    """``launcher`` is the name of a tool, kept as written."""
    path = _write(tmp_path, "cached", MINIMAL + 'launcher = "ccache"\n')
    (combination,) = load_case(path)
    assert combination.launcher == "ccache"


def test_a_project_without_a_compiler_leaves_it_out_of_the_id(tmp_path: Path) -> None:
    """A project that compiles nothing names no compiler."""
    path = _write(
        tmp_path,
        "with_tests",
        """
[[run]]
steps = ["configure", "test"]
cmake = "4.4.5"
generator = "Ninja"
report = "expected/report.json"
""",
    )
    (combination,) = load_case(path)
    assert combination.compiler is None
    assert combination.id == "with_tests-cmake4.4.5-ninja"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(("", "colour = 1\n"), r"unknown keys \['colour'\] at the top level", id="top"),
        pytest.param(("[[run]]\n", "[[run]]\nlaunch = []\n"), r"run 1: unknown keys", id="run"),
        pytest.param(("report.json", "{arch}.json"), r"unknown placeholder \{arch\}", id="field"),
        pytest.param(("report.json", "{label}.json"), r"\{label\} in .*no label", id="no-label"),
        pytest.param(('"4.4.5"', '"4.4"'), r"bad cmake \['4.4'\]", id="version"),
        pytest.param(('"4.4.5"', "[]"), r"cmake must not be an empty list", id="empty-axis"),
        pytest.param(('"Ninja"', '"Xcode"'), r"bad generator \['Xcode'\]", id="generator"),
        pytest.param(('"gcc-14"', '"gcc14"'), r"bad compiler \['gcc14'\]", id="compiler"),
        pytest.param(('"build"]', '"bulid"]'), r"unknown steps \['bulid'\]", id="step"),
        pytest.param(
            ('report = "expected/report.json"\n', ""),
            r"needs expected, report or both",
            id="output",
        ),
        pytest.param(
            ("report", "expected"), r"expected and a non-empty queries go together", id="no-queries"
        ),
        pytest.param(
            ("", 'queries = ["meta"]\n'), r"expected and a non-empty queries", id="no-expected"
        ),
        pytest.param(("", 'queries = ["mtea"]\n'), r"unknown query 'mtea'; known: \[", id="query"),
        pytest.param(
            ("", 'queries = ["meta", "meta"]\n'), r"queries names \['meta'\] more", id="twice"
        ),
        pytest.param(
            ("[[run]]", "[query.x]\nsql = ''\n[[run]]"), r"query\.x needs sql", id="no-sql"
        ),
        pytest.param(
            ("[[run]]", "[query.x]\nsq = 'SELECT 1'\n[[run]]"),
            r"unknown keys \['sq'\] at query\.x",
            id="sql",
        ),
        pytest.param(("", "query = 1\n"), r"query must be a table of", id="query-table"),
        pytest.param(
            ("report =", 'expected = "e.txt"\nqueries = ["meta"]\nperfetto ='),
            r"perfetto needs report",
            id="perfetto",
        ),
        pytest.param(("", '[sleep]\n"a.o" = 0.5\n'), r"whole milliseconds", id="sleep"),
        pytest.param(("", 'fails = ["test"]\n'), r"fails names \['test'\], which", id="fails"),
        pytest.param(
            ('"build"]', '"build", "test"]\nfails = ["test"]'), r"cannot name test", id="fails-test"
        ),
        pytest.param(("", 'build = "-v"\n'), r"build must be a list", id="build"),
        pytest.param(("", "launcher = []\n"), r"launcher must be a string", id="launcher"),
        pytest.param(("[[run]]", "[run]"), r"at least one \[\[run\]\]", id="no-run"),
        pytest.param(
            ("[[run]]", "[[run"), r"Expected '\]\]' at the end of an array declaration", id="toml"
        ),
    ],
)
def test_an_invalid_case_is_refused_with_the_file_named(
    tmp_path: Path, change: tuple[str, str], message: str
) -> None:
    """Each mistake is an error that starts with the path of the file."""
    old, new = change
    text = MINIMAL.replace(old, new, 1) if old else new + MINIMAL
    path = _write(tmp_path, "chain", text)
    with pytest.raises(CaseError, match=message) as raised:
        load_case(path)
    assert normalize(str(raised.value)).startswith(f"{path}:")


def test_two_combinations_with_one_id_are_refused(tmp_path: Path) -> None:
    """Two runs with the same axes need a label to tell them apart."""
    _write(tmp_path, "chain", MINIMAL + MINIMAL[MINIMAL.index("[[run]]") :])
    with pytest.raises(CaseError, match=r"id chain-cmake4\.4\.5-ninja-gcc14 is used twice"):
        load_cases(tmp_path)


def test_every_case_of_the_test_projects_loads() -> None:
    """The checked-in case files are valid and their ids are unique."""
    load_cases(PROJECTS)
