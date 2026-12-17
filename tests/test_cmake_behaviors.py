"""What CMake's instrumentation actually does where the manual is silent.

Each test pins one observed behaviour of the CMake under test; CI runs the
file once per release line in its matrix. The findings, with dates and
versions, are written up in docs/cmake-behaviors.md; when a test here
starts failing on a new release, that document needs a new row.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CAPTURE_STUB, CMakeProject, InstrumentationQuery

pytestmark = [pytest.mark.cmake, pytest.mark.slow]

CHAIN_BUILD_STEPS = {"custom": 3, "compile": 3, "link": 3}


def test_late_query_fires_the_hook_but_records_no_build_steps(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """A query written after generate is honoured by `cmake --build` only halfway.

    The hook fires and the callback runs, but the index holds a single
    cmakeBuild snippet: the launcher that records compile, link and custom
    steps is baked into the build system at generate time, and CMake does
    not regenerate on its own when a query appears. A reconfigure fixes it.
    """
    project = make_project("chain", tmp_path, cmake_binary)
    project.configure()
    project.write_query(
        InstrumentationQuery(hooks=("postCMakeBuild",), callbacks=(project.callback,))
    )

    result = project.build()
    assert "Re-running CMake" not in result.stdout
    assert project.captured()[-1].roles() == {"cmakeBuild": 1}

    project.configure()
    project.build()
    roles = project.captured()[-1].roles()
    assert {role: roles[role] for role in CHAIN_BUILD_STEPS} == CHAIN_BUILD_STEPS


def test_hooks_without_callbacks_throw_the_data_away(tmp_path: Path, cmake_binary: Path) -> None:
    """With a hook but no callback, CMake indexes, nobody reads, and the files are gone."""
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(InstrumentationQuery(hooks=("postCMakeBuild",)))
    project.configure()
    project.build()

    assert project.snippet_files() == []
    index_dir = project.data_dir / "index"
    assert not index_dir.exists() or list(index_dir.iterdir()) == []


def test_without_hooks_snippets_accumulate_across_builds(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """An options-only query collects data that nothing ever indexes or deletes.

    The first build of the chain leaves twelve snippets (configure, generate,
    three custom, three compile, three link, cmakeBuild); a second, no-op
    build adds one more cmakeBuild.
    """
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(InstrumentationQuery(options=("dynamicSystemInformation",)))
    project.configure()
    project.build()
    assert len(project.snippet_files()) == 12
    project.build()
    assert len(project.snippet_files()) == 13


def test_post_generate_indexes_configure_and_generate(tmp_path: Path, cmake_binary: Path) -> None:
    """The postGenerate hook fires at the end of configure with exactly its two steps."""
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(hooks=("postGenerate",), callbacks=(project.callback,))
    )
    project.configure()

    captured = project.captured()
    assert [capture.hook for capture in captured] == ["postGenerate"]
    assert captured[0].roles() == {"configure": 1, "generate": 1}


def test_cmake_install_records_one_cmake_install_snippet(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`cmake --install` fires postCMakeInstall with a cmakeInstall snippet and nothing else.

    The per-script `install` role the manual lists did not appear for this
    project's single install rule.
    """
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postCMakeBuild", "postCMakeInstall"), callbacks=(project.callback,)
        )
    )
    project.configure()
    project.build()
    project.install(tmp_path / "prefix")

    captured = project.captured()
    assert [capture.hook for capture in captured] == ["postCMakeBuild", "postCMakeInstall"]
    assert captured[1].roles() == {"cmakeInstall": 1}


def test_workflow_fires_each_step_hook_then_an_empty_workflow_index(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Inside `cmake --workflow` the per-step hooks fire as usual.

    postGenerate, postCMakeBuild and postCTest each get their own index, so
    by the time postCMakeWorkflow fires there is nothing left to list and
    its index is empty. A callback must tolerate an empty index.
    """
    project = make_project("workflow", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postGenerate", "postCMakeBuild", "postCTest", "postCMakeWorkflow"),
            callbacks=(project.callback,),
        )
    )
    project.workflow("all")

    captured = project.captured()
    assert [capture.hook for capture in captured] == [
        "postGenerate",
        "postCMakeBuild",
        "postCTest",
        "postCMakeWorkflow",
    ]
    assert captured[0].roles() == {"configure": 1, "generate": 1}
    assert captured[1].roles() == {"cmakeBuild": 1, "compile": 1, "link": 1}
    assert captured[2].roles() == {"ctest": 1, "test": 1}
    assert captured[3].snippets == ()


def test_ctest_records_tests_without_the_dashboard_variable(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """A plain query is enough for ctest; CTEST_USE_INSTRUMENTATION is a dashboard affair."""
    assert "CTEST_USE_INSTRUMENTATION" not in os.environ
    project = make_project("with_tests", tmp_path, cmake_binary)
    project.write_query(InstrumentationQuery(hooks=("postCTest",), callbacks=(project.callback,)))
    project.configure()
    project.run_ctest()

    roles = project.captured()[0].roles()
    assert roles["ctest"] == 1
    assert roles["test"] == 4


def test_data_version_follows_the_cmake_minor_line(tmp_path: Path, cmake_binary: Path) -> None:
    """Snippets and index carry data version 1.0 on 4.3, 1.1 on 4.4 and 1.2 on 4.5."""
    _, minor, _ = cmake_version_of(cmake_binary)
    expected_minor = {3: 0, 4: 1, 5: 2}.get(minor)
    if expected_minor is None:
        pytest.skip(f"no recorded expectation for CMake 4.{minor}")

    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(hooks=("postGenerate",), callbacks=(project.callback,))
    )
    project.configure()

    capture = project.captured()[0]
    assert capture.index["version"] == {"major": 1, "minor": expected_minor}
    assert capture.snippets[0]["version"] == {"major": 1, "minor": expected_minor}


def test_unknown_option_fails_the_configure(tmp_path: Path, cmake_binary: Path) -> None:
    """An option the CMake does not know is a hard configure error, not an ignored line."""
    _, minor, _ = cmake_version_of(cmake_binary)
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postGenerate",),
            callbacks=(project.callback,),
            options=("noSuchOption",),
            minor=max(minor - 3, 0),
        )
    )
    with pytest.raises(subprocess.CalledProcessError) as raised:
        project.configure()
    assert "Not a valid option" in raised.value.stderr


def test_query_for_a_newer_minor_is_ignored_whole(tmp_path: Path, cmake_binary: Path) -> None:
    """A query for a minor the CMake does not know is skipped silently, hooks and all."""
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(hooks=("postGenerate",), callbacks=(project.callback,), minor=99)
    )
    project.configure()
    assert project.captured() == []


def test_compile_trace_does_not_add_the_compiler_flag(tmp_path: Path, cmake_binary: Path) -> None:
    """The option collects what -ftime-trace writes; without the flag traceFile is null."""
    _, minor, _ = cmake_version_of(cmake_binary)
    if minor < 4:
        pytest.skip("compileTrace needs CMake 4.4")
    project = make_project("chain", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postCMakeBuild",),
            callbacks=(project.callback,),
            options=("compileTrace",),
            minor=1,
        )
    )
    project.configure()
    project.build()
    compiles = project.captured()[-1].with_role("compile")
    assert compiles
    assert all(snippet["traceFile"] is None for snippet in compiles)


CTEST_PROBE = """\
import json, subprocess, sys
build = json.load(open(sys.argv[-1]))["buildDir"]
try:
    subprocess.run(
        [sys.argv[1], "--show-only=json-v1", "--test-dir", build],
        capture_output=True, timeout=3, check=True,
    )
    outcome = "listed"
except subprocess.TimeoutExpired:
    outcome = "hung"
open(sys.argv[2], "w").write(outcome)
"""


@pytest.mark.parametrize(
    ("hooks", "outcome"),
    [(("postGenerate", "postCTest"), "hung"), (("postGenerate",), "listed")],
)
def test_ctest_inside_a_callback_waits_on_the_indexing_lock(
    tmp_path: Path, cmake_binary: Path, hooks: tuple[str, ...], outcome: str
) -> None:
    """With a postCTest hook registered, a ctest run from a callback never returns.

    The probe gives it three seconds and records whether it came back. The
    lock is ``.cmake/instrumentation/v1/.index.lock``; ctest takes it for
    its own indexing, even to list tests, but only when ctest has a hook to
    index for. Without ``postCTest`` the same call returns at once.
    """
    probe = tmp_path / "probe.py"
    probe.write_text(CTEST_PROBE, encoding="utf-8")
    result = tmp_path / "outcome"
    project = make_project("with_tests", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=hooks,
            callbacks=(f"{sys.executable} {probe} {project.ctest} {result}",),
        )
    )
    project.configure()
    assert result.read_text(encoding="utf-8") == outcome


def test_a_test_has_no_command_before_its_program_is_built(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`ctest --show-only` omits the command of a test whose executable does not exist yet."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 4.3)\n"
        "project(prog C)\n"
        "enable_testing()\n"
        "add_executable(prog main.c)\n"
        "add_test(NAME runs COMMAND prog)\n",
        encoding="utf-8",
    )
    (source / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    project = CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake_binary,
        generator="Ninja",
        capture_root=tmp_path / "capture",
    )

    def command() -> object:
        listing = json.loads(project.run_ctest("--show-only=json-v1").stdout)
        return listing["tests"][0].get("command")

    project.configure()
    assert command() is None
    project.build()
    assert command() is not None


def test_declared_query_takes_effect_in_its_own_configure_and_leaves_with_the_call(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`cmake_instrumentation()` records the configure that makes the call, and stops with it.

    The query lands in ``query/generated``, so ``postGenerate`` fires in the
    same configure. A File API query from ``cmake_file_api(QUERY)`` is a shared
    one: its answers sit at the top of the index's ``reply``, not under a
    client. Reconfiguring without the calls deletes both queries and the reply;
    what the first run recorded stays.
    """
    project = make_project("declared", tmp_path, cmake_binary)
    callback = ";".join((sys.executable, str(CAPTURE_STUB), str(project.capture_root)))
    generated = project.instrumentation_dir / "query" / "generated"

    def newest_reply() -> dict[str, object]:
        """What the newest index lists, or nothing when CMake left no index."""
        reply_dir = project.build_dir / ".cmake" / "api" / "v1" / "reply"
        indexes = sorted(reply_dir.glob("index-*"))
        if not indexes:
            return {}
        return json.loads(indexes[-1].read_text(encoding="utf-8"))["reply"]

    project.configure(f"-DCALLBACK={callback}")
    configured = project.captured()
    assert [capture.hook for capture in configured] == ["postGenerate"]
    assert sorted(snippet["role"] for snippet in configured[0].snippets) == [
        "configure",
        "generate",
    ]
    assert len(list(generated.glob("*.json"))) == 1
    assert "codemodel-v2" in newest_reply()

    project.build()
    built = project.captured()
    assert [capture.hook for capture in built] == ["postGenerate", "postCMakeBuild"]
    assert "custom" in built[1].roles()

    project.configure("-DNO_QUERY=ON")
    assert not list(generated.glob("*.json"))
    assert "codemodel-v2" not in newest_reply()
    assert len(project.captured()) == 2

    (project.source_dir / "in.txt").write_text("changed\n", encoding="utf-8")
    project.build()
    assert len(project.captured()) == 2
