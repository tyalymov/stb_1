"""What CMake's instrumentation actually does where the manual is silent.

Each test pins one observed behaviour of the CMake under test; CI runs the
file once per release line in its matrix. The findings, with dates and
versions, are written up in docs/cmake-behaviors.md; when a test here
starts failing on a new release, that document needs a new row.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import cmake_version_of, make_project
from tests.support.cmake import CAPTURE_STUB, CMakeProject, InstrumentationQuery, Json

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
    The cmakeBuild snippet names no content file either: no configure ran
    with the query in place, so there is no content file to name.
    """
    project = make_project("chain", tmp_path, cmake_binary)
    project.configure()
    project.write_query(
        InstrumentationQuery(hooks=("postCMakeBuild",), callbacks=(project.callback,))
    )

    result = project.build()
    assert "Re-running CMake" not in result.stdout
    late = project.captured()[-1]
    assert late.roles() == {"cmakeBuild": 1}
    assert "cmakeContent" not in late.snippets[0]
    assert not (project.data_dir / "content").exists()

    project.configure()
    project.build()
    built = project.captured()[-1]
    roles = built.roles()
    assert {role: roles[role] for role in CHAIN_BUILD_STEPS} == CHAIN_BUILD_STEPS
    assert all(snippet["cmakeContent"] for snippet in built.snippets)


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


def test_a_plain_build_tool_run_arrives_with_the_next_hook(
    tmp_path: Path, cmake_binary: Path, generator: str
) -> None:
    """A build run straight through ninja or make has no hook of its own.

    It still writes snippets: `build` for the whole tool run, plus `compile`
    and `link`. They wait in the data dir and arrive with whatever hook comes
    next, here a ctest run's postCTest. The `build` interval holds the steps.
    """
    project = make_project("workflow", tmp_path, cmake_binary, generator)
    project.write_query(
        InstrumentationQuery(
            hooks=("postGenerate", "postCMakeBuild", "postCTest"), callbacks=(project.callback,)
        )
    )
    project.configure()
    run_build_tool(project)
    waited_snippet(project, "build")

    assert [capture.hook for capture in project.captured()] == ["postGenerate"]
    waiting = [json.loads(path.read_text(encoding="utf-8")) for path in project.snippet_files()]
    assert sorted(snippet["role"] for snippet in waiting) == ["build", "compile", "link"]

    project.run_ctest()
    swept = project.captured()[-1]
    assert swept.hook == "postCTest"
    assert swept.roles() == {"build": 1, "compile": 1, "link": 1, "ctest": 1, "test": 1}
    (build,) = swept.with_role("build")
    for step in swept.with_role("compile") + swept.with_role("link"):
        assert build["timeStart"] <= step["timeStart"] <= end_of(build)


def test_a_plain_ninja_run_ends_after_ninja_has_returned(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """The `build` snippet of a ninja run ends tens of milliseconds after ninja exits.

    The snippet comes from a helper the build starts first, `ctest
    --start-instrumentation`, and the end it records lies 35 to 55 ms past
    the moment ninja returned. A command started right after ninja, such as
    ctest, can therefore start before the build "ends". Under make the lag
    was sometimes only a few milliseconds, too little to pin.
    """
    project = make_project("workflow", tmp_path, cmake_binary)
    # No hook, so nothing indexes the snippet away before the test reads it.
    project.write_query(InstrumentationQuery(options=("dynamicSystemInformation",)))
    project.configure()
    run_build_tool(project)
    returned = time.time() * 1000
    assert end_of(waited_snippet(project, "build")) > returned


def test_each_snippet_but_a_test_names_the_content_file_of_its_configure(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """`cmakeContent` ties the snippets of a build and a ctest run to their configure.

    Every configure writes a new content file, also when nothing changed. A
    CMake re-run inside `cmake --build` gets its own postGenerate first, and
    the build's snippets name the content file of that re-run. The `test`
    snippets of a ctest run have no `cmakeContent` key at all.
    """
    project = make_project("workflow", tmp_path, cmake_binary)
    project.write_query(
        InstrumentationQuery(
            hooks=("postGenerate", "postCMakeBuild", "postCTest"), callbacks=(project.callback,)
        )
    )
    project.configure()
    project.configure()
    first, second = (capture.snippets for capture in project.captured())
    assert {snippet["cmakeContent"] for snippet in first} != {
        snippet["cmakeContent"] for snippet in second
    }

    with (project.source_dir / "CMakeLists.txt").open("a", encoding="utf-8") as cmakelists:
        cmakelists.write("# edited\n")
    project.build()
    rerun, build = project.captured()[2:]
    assert (rerun.hook, build.hook) == ("postGenerate", "postCMakeBuild")
    (content,) = {snippet["cmakeContent"] for snippet in rerun.snippets}
    assert content not in {snippet["cmakeContent"] for snippet in first + second}
    assert {snippet["cmakeContent"] for snippet in build.snippets} == {content}

    project.run_ctest()
    tested = project.captured()[-1]
    assert [snippet["cmakeContent"] for snippet in tested.with_role("ctest")] == [content]
    assert all("cmakeContent" not in snippet for snippet in tested.with_role("test"))


def test_the_content_file_is_named_by_the_utc_end_of_generate(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """The time in `content/cmake-<time>.json` is UTC, and its four digits are milliseconds.

    The configure runs with the local time eight hours behind UTC. The name
    `...T19-46-44-0911` means 911 ms, padded to four digits, so the name does
    not compare as a string with a time that has three digits of
    milliseconds. The time is the end of the generate step.
    """
    project = inline_project(tmp_path, cmake_binary, "project(utc NONE)\n")
    project.write_query(
        InstrumentationQuery(hooks=("postGenerate",), callbacks=(project.callback,))
    )
    project.set_env(TZ="America/Los_Angeles")
    project.configure()

    (generate,) = project.captured()[0].with_role("generate")
    match = re.fullmatch(
        r"content/cmake-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-(\d{4})\.json",
        generate["cmakeContent"],
    )
    assert match is not None
    named = datetime.strptime(match[1], "%Y-%m-%dT%H-%M-%S").replace(tzinfo=UTC)
    named_ms = named.timestamp() * 1000 + int(match[2])
    assert abs(named_ms - end_of(generate)) <= 5


def test_an_interrupted_cmake_build_is_recorded_from_4_5_on(
    tmp_path: Path, cmake_binary: Path
) -> None:
    """Ctrl-C in `cmake --build` fires no hook; what it left arrives with the next build.

    The steps that finished before the interrupt stay in the data dir, and
    the step that was running leaves nothing. From 4.5 on CMake also writes
    a cmakeBuild snippet with result 130 for the interrupted run, so the next
    build's index holds two builds. On 4.3 and 4.4 there is no such snippet,
    and the finished steps start before the only cmakeBuild in the index.
    """
    project = inline_project(
        tmp_path,
        cmake_binary,
        "project(interrupted C)\n"
        "add_executable(app main.c)\n"
        "add_custom_target(slow\n"
        "  COMMAND ${CMAKE_COMMAND} -E touch ${CMAKE_BINARY_DIR}/started\n"
        "  COMMAND ${CMAKE_COMMAND} -E sleep 30)\n",
    )
    project.write_query(
        InstrumentationQuery(
            hooks=("postGenerate", "postCMakeBuild"), callbacks=(project.callback,)
        )
    )
    project.configure()
    interrupt_build(project, target="slow", marker=project.build_dir / "started")
    assert [capture.hook for capture in project.captured()] == ["postGenerate"]

    project.build("--target", "app")
    captured = project.captured()
    assert [capture.hook for capture in captured] == ["postGenerate", "postCMakeBuild"]
    (touched,) = captured[1].with_role("custom")
    builds = sorted(captured[1].with_role("cmakeBuild"), key=lambda snippet: snippet["timeStart"])
    if cmake_version_of(cmake_binary)[:2] >= (4, 5):
        assert [build["result"] for build in builds] == [130, 0]
        assert builds[0]["timeStart"] <= touched["timeStart"] <= end_of(builds[0])
    else:
        assert [build["result"] for build in builds] == [0]
        assert touched["timeStart"] < builds[0]["timeStart"]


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


def inline_project(tmp_path: Path, cmake: Path, body: str) -> CMakeProject:
    """A Ninja project from a few CMake lines, with a ``main.c`` that returns 0."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "CMakeLists.txt").write_text(
        f"cmake_minimum_required(VERSION 4.3)\n{body}", encoding="utf-8"
    )
    (source / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    return CMakeProject(
        source_dir=source,
        build_dir=tmp_path / "build",
        cmake=cmake,
        generator="Ninja",
        capture_root=tmp_path / "capture",
    )


def run_build_tool(project: CMakeProject) -> None:
    """Build with ninja or make directly, the way a user does without ``cmake --build``."""
    tool = "ninja" if project.generator == "Ninja" else "make"
    subprocess.run([tool, "-C", str(project.build_dir)], capture_output=True, check=True)


def interrupt_build(project: CMakeProject, *, target: str, marker: Path) -> None:
    """Start ``cmake --build`` for ``target`` and press Ctrl-C once ``marker`` appears.

    SIGINT goes to the whole process group, as a terminal sends it. The short
    wait after the marker lets the step that wrote it finish and record itself.
    """
    process = subprocess.Popen(
        [str(project.cmake), "--build", str(project.build_dir), "--target", target],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 20
    while not marker.exists():
        assert time.monotonic() < deadline, f"{marker.name} never appeared"
        time.sleep(0.05)
    time.sleep(0.3)
    os.killpg(process.pid, signal.SIGINT)
    process.wait(timeout=10)


def waited_snippet(project: CMakeProject, role: str) -> Json:
    """The one snippet of ``role`` in the data dir, waiting up to ten seconds for it.

    The ``build`` snippet of a ninja or make run is written by a helper
    process after the tool has exited, so it may not be there yet.
    """
    deadline = time.monotonic() + 10
    while True:
        found = [
            snippet
            for snippet in (
                json.loads(path.read_text(encoding="utf-8")) for path in project.snippet_files()
            )
            if snippet["role"] == role
        ]
        if found or time.monotonic() > deadline:
            (snippet,) = found
            return snippet
        time.sleep(0.05)


def end_of(snippet: Json) -> int:
    """When a snippet's step ended, in milliseconds since the epoch."""
    return snippet["timeStart"] + snippet["duration"]
