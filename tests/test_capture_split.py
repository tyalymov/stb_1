"""Splitting one index into operations by role and time, without touching the disk."""

from __future__ import annotations

from longpole.capture import NewOperation, Snippet, split
from tests.support.text import normalize

OLD = "content/cmake-2026-12-20T19-46-26-0651.json"
NEW = "content/cmake-2026-12-20T19-55-59-0789.json"


def _snippet(
    name: str,
    role: str,
    start_ms: int,
    duration_ms: int = 0,
    content: str | None = OLD,
    result: int | None = 0,
) -> Snippet:
    """A snippet as the index would list it; a ``test`` snippet names no content file."""
    return Snippet(
        name=f"{name}.json",
        role=role,
        start_ms=start_ms,
        duration_ms=duration_ms,
        content=None if role == "test" else content,
        trace_file=None,
        result=result,
    )


def _names(operation: NewOperation) -> list[str]:
    """The snippet names of an operation, without the ``.json``."""
    return [snippet.name.removesuffix(".json") for snippet in operation.snippets]


def _shape(operations: tuple[NewOperation, ...]) -> list[tuple[str, int, list[str]]]:
    """Kind, start and snippet names of each operation, in the order ``split`` gave them."""
    return [(op.kind, op.start_ms, _names(op)) for op in operations]


def test_an_empty_index_has_no_operations_and_no_warnings() -> None:
    """A ``postCMakeWorkflow`` index lists nothing."""
    assert split([]) == ((), ())


def test_configure_and_generate_form_one_configure_per_content_file() -> None:
    """Two configures in one index stay apart; each starts with its earliest snippet."""
    operations, warnings = split(
        [
            _snippet("generate-1", "generate", 1500, 100),
            _snippet("configure-1", "configure", 1000, 400),
            _snippet("configure-2", "configure", 5000, 400, content=NEW),
            _snippet("generate-2", "generate", 5500, 100, content=NEW),
        ]
    )
    assert _shape(operations) == [
        ("configure", 1000, ["configure-1", "generate-1"]),
        ("configure", 5000, ["configure-2", "generate-2"]),
    ]
    assert [op.content for op in operations] == [OLD, NEW]
    assert warnings == ()


def test_a_build_holds_the_steps_that_start_inside_it_bounds_included() -> None:
    """``cmake --build`` and a plain ``ninja`` run are both builds; a step one ms late is not."""
    operations, warnings = split(
        [
            _snippet("cmakeBuild", "cmakeBuild", 1000, 500),
            _snippet("compile-first", "compile", 1000, 50),
            _snippet("link-last", "link", 1500, 50),
            _snippet("build", "build", 3000, 200),
            _snippet("custom", "custom", 3100, 10),
            _snippet("compile-late", "compile", 3201, 10),
        ]
    )
    assert _shape(operations) == [
        ("build", 1000, ["cmakeBuild", "compile-first", "link-last"]),
        ("build", 3000, ["build", "custom"]),
    ]
    (warning,) = warnings
    assert normalize(warning).endswith("holds them: 1 compile")


def test_two_builds_in_one_index_split_their_steps_by_time() -> None:
    """An interrupted ``cmake --build`` arrives with the next one on CMake 4.5."""
    operations, warnings = split(
        [
            _snippet("cmakeBuild-interrupted", "cmakeBuild", 1000, 900),
            _snippet("custom-1", "custom", 1200, 100),
            _snippet("cmakeBuild-next", "cmakeBuild", 4000, 900),
            _snippet("compile-2", "compile", 4100, 100),
            _snippet("link-2", "link", 4300, 100),
        ]
    )
    assert _shape(operations) == [
        ("build", 1000, ["cmakeBuild-interrupted", "custom-1"]),
        ("build", 4000, ["cmakeBuild-next", "compile-2", "link-2"]),
    ]
    assert warnings == ()


def test_tests_join_their_ctest_and_install_steps_a_build_or_an_install() -> None:
    """``--target install`` writes ``install`` inside the build; a zero-length install holds one."""
    operations, warnings = split(
        [
            _snippet("ctest", "ctest", 1000, 300),
            _snippet("test-b", "test", 1100, 50),
            _snippet("test-a", "test", 1100, 50),
            _snippet("cmakeInstall", "cmakeInstall", 2000, 0),
            _snippet("install-alone", "install", 2000, 0),
            _snippet("cmakeBuild", "cmakeBuild", 3000, 90),
            _snippet("install-target", "install", 3080, 5),
            _snippet("build", "build", 4000, 90),
            _snippet("install-ninja", "install", 4010, 5),
        ]
    )
    assert _shape(operations) == [
        ("test", 1000, ["ctest", "test-a", "test-b"]),
        ("install", 2000, ["cmakeInstall", "install-alone"]),
        ("build", 3000, ["cmakeBuild", "install-target"]),
        ("build", 4000, ["build", "install-ninja"]),
    ]
    assert warnings == ()


def test_a_head_holds_only_the_roles_of_its_own_kind() -> None:
    """A compile, a link or an install inside a ctest run and a test inside a build stay out."""
    operations, warnings = split(
        [
            _snippet("cmakeBuild", "cmakeBuild", 1000, 1000),
            _snippet("test", "test", 1100, 10),
            _snippet("ctest", "ctest", 3000, 1000),
            _snippet("compile", "compile", 3100, 10),
            _snippet("link", "link", 3200, 10),
            _snippet("install", "install", 3300, 10),
        ]
    )
    assert _shape(operations) == [
        ("build", 1000, ["cmakeBuild"]),
        ("test", 3000, ["ctest"]),
    ]
    (warning,) = warnings
    assert normalize(warning).endswith("holds them: 1 compile, 1 install, 1 link, 1 test")


def test_steps_of_a_build_interrupted_before_4_5_are_one_summary_warning() -> None:
    """CMake 4.3 and 4.4 keep the finished steps but write no ``cmakeBuild`` for them."""
    _, warnings = split(
        [
            *(_snippet(f"compile-{n}", "compile", 100 + n, 10) for n in range(5)),
            _snippet("custom", "custom", 200, 10),
            _snippet("cmakeBuild", "cmakeBuild", 1000, 100),
        ]
    )
    (warning,) = warnings
    assert normalize(warning).endswith("holds them: 5 compile, 1 custom")


def test_overlapping_builds_give_a_step_to_the_one_that_started_last() -> None:
    """Two heads can hold one start, and the one that started last ran the step.

    The ``build`` snippet of a plain ninja or make run ends after the tool returned
    (docs/cmake-behaviors.md, row 22).
    """
    operations, _ = split(
        [
            _snippet("outer", "cmakeBuild", 1000, 1000),
            _snippet("inner", "build", 1200, 300),
            _snippet("compile-outer", "compile", 1100, 10),
            _snippet("compile-inner", "compile", 1300, 10),
        ]
    )
    assert _shape(operations) == [
        ("build", 1000, ["outer", "compile-outer"]),
        ("build", 1200, ["inner", "compile-inner"]),
    ]


def test_a_step_joins_only_a_build_of_its_own_configure() -> None:
    """The newer head started later and holds the start of the older configure's compile too."""
    operations, warnings = split(
        [
            _snippet("build-old", "build", 1000, 1000),
            _snippet("cmakeBuild-new", "cmakeBuild", 1500, 1000, content=NEW),
            _snippet("compile-old", "compile", 1600, 10),
            _snippet("compile-new", "compile", 1700, 10, content=NEW),
        ]
    )
    assert _shape(operations) == [
        ("build", 1000, ["build-old", "compile-old"]),
        ("build", 1500, ["cmakeBuild-new", "compile-new"]),
    ]
    assert warnings == ()


def test_a_plain_build_takes_the_step_that_was_running_when_it_started() -> None:
    """The build still starts when its head says."""
    operations, warnings = split(
        [
            _snippet("compile", "compile", 999, 101),
            _snippet("build", "build", 1000, 500),
        ]
    )
    assert _shape(operations) == [("build", 1000, ["compile", "build"])]
    assert warnings == ()


def test_a_step_that_started_before_its_head_needs_one_plain_build_of_its_configure() -> None:
    """Not a ``cmakeBuild``, not two builds, not a build of another configure."""
    _, warnings = split(
        [
            _snippet("compile-before-cmake-build", "compile", 999, 100),
            _snippet("cmakeBuild", "cmakeBuild", 1000, 500),
            _snippet("compile-before-two", "compile", 2999, 100),
            _snippet("build-1", "build", 3000, 500),
            _snippet("build-2", "build", 3050, 500),
            _snippet("compile-of-another", "compile", 4999, 100, content=NEW),
            _snippet("build-3", "build", 5000, 500),
        ]
    )
    (warning,) = warnings
    assert normalize(warning).endswith("holds them: 3 compile")


def test_an_operation_without_a_content_file_is_skipped_with_one_warning() -> None:
    """A tree configured before the query existed names no configure; its steps go too."""
    operations, warnings = split(
        [
            _snippet("cmakeBuild", "cmakeBuild", 1000, 500, content=None),
            _snippet("compile", "compile", 1100, 10, content=None),
            _snippet("ctest", "ctest", 2000, 500, content=None),
            _snippet("test", "test", 2100, 10),
            _snippet("cmakeInstall", "cmakeInstall", 3000, 0),
        ]
    )
    assert _shape(operations) == [("install", 3000, ["cmakeInstall"])]
    (warning,) = warnings
    unkeyed = "they name no configure: 1 cmakeBuild, 1 compile, 1 ctest, 1 test;"
    assert unkeyed in normalize(warning)


def test_unknown_roles_are_left_out_with_one_warning() -> None:
    operations, warnings = split(
        [
            _snippet("cmakeBuild", "cmakeBuild", 1000, 500),
            _snippet("package", "cpack", 1200, 10),
            _snippet("scan", "scan", 1100, 10),
            _snippet("scan-new", "scan", 7000, 10, content=NEW),
            _snippet("lost", "lost", 8000, 10, content=None),
        ]
    )
    assert _shape(operations) == [("build", 1000, ["cmakeBuild"])]
    (warning,) = warnings
    assert normalize(warning).endswith("does not know: 1 cpack, 1 lost, 2 scan")


def test_one_index_holds_operations_of_two_configures() -> None:
    """A plain build of the old configure arrives with a reconfigure and a build of the new."""
    operations, warnings = split(
        [
            _snippet("cmakeBuild", "cmakeBuild", 5000, 900, content=NEW),
            _snippet("compile-new", "compile", 5800, 50, content=NEW),
            _snippet("configure", "configure", 5100, 300, content=NEW),
            _snippet("generate", "generate", 5400, 100, content=NEW),
            _snippet("build", "build", 1000, 900),
            _snippet("compile-old", "compile", 1100, 50),
        ]
    )
    assert [(op.kind, op.start_ms, op.content) for op in operations] == [
        ("build", 1000, OLD),
        ("build", 5000, NEW),
        ("configure", 5100, NEW),
    ]
    assert _names(operations[1]) == ["cmakeBuild", "compile-new"]
    assert warnings == ()


def test_operations_that_start_together_are_ordered_by_kind() -> None:
    """The order does not depend on the order of the index."""
    snippets = [
        _snippet("ctest", "ctest", 1000, 10),
        _snippet("cmakeBuild", "cmakeBuild", 1000, 10),
    ]
    forward, _ = split(snippets)
    backward, _ = split(list(reversed(snippets)))
    assert [op.kind for op in forward] == ["build", "test"]
    assert forward == backward


def test_a_configure_whose_generate_failed_is_dropped_with_a_warning() -> None:
    """It names the content file of the configure before it, whose key it must not take."""
    operations, warnings = split(
        [
            _snippet("configure-failed", "configure", 1_796_083_201_000, 300),
            _snippet("generate-failed", "generate", 1_796_083_201_300, 50, result=-1),
            _snippet("configure", "configure", 1_796_083_205_000, 300, content=NEW),
            _snippet("generate", "generate", 1_796_083_205_300, 50, content=NEW),
        ]
    )
    assert _shape(operations) == [("configure", 1_796_083_205_000, ["configure", "generate"])]
    assert operations[0].content == NEW
    (warning,) = warnings
    warning = normalize(warning)
    assert "2026-12-01_00-00-01.000" in warning and "ended with -1" in warning


def test_a_failed_first_configure_gets_the_failed_generate_warning() -> None:
    """With no configure before it, it names no content file, yet it is no unkeyed operation."""
    operations, warnings = split(
        [
            _snippet("configure-failed", "configure", 1_796_083_201_000, 300, content=None),
            _snippet("generate-failed", "generate", 1_796_083_201_300, 50, content=None, result=1),
            _snippet("configure", "configure", 1_796_083_205_000, 300, content=NEW),
            _snippet("generate", "generate", 1_796_083_205_300, 50, content=NEW),
        ]
    )
    assert _shape(operations) == [("configure", 1_796_083_205_000, ["configure", "generate"])]
    (warning,) = warnings
    warning = normalize(warning)
    assert "generate failed is not stored" in warning and "ended with 1" in warning


def test_a_generate_without_a_result_is_not_a_failure() -> None:
    """Older data may lack ``result``; only a non-zero one drops the configure."""
    operations, warnings = split(
        [
            _snippet("configure", "configure", 1000, 300, result=None),
            _snippet("generate", "generate", 1300, 50, result=None),
        ]
    )
    assert _shape(operations) == [("configure", 1000, ["configure", "generate"])]
    assert warnings == ()
