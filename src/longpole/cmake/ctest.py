"""Read ``ctest --show-only=json-v1`` into the test definitions of a run.

The listing is what ``ctest`` knows before any test runs: each test's name,
command, properties and the ``add_test`` call that made it. It is the only
place a test's program and working directory are written down, so the run
keeps them for the stage that matches a test to the artifact it runs.
"""

from __future__ import annotations

from longpole.cmake.fileapi import backtrace
from longpole.errors import CMakeToolError
from longpole.jsonfields import FieldError, Fields, Json
from longpole.paths import PathRoots
from longpole.run import TestDefinition


def tests_from_listing(
    doc: Json, roots: PathRoots, *, build_dir: str
) -> tuple[TestDefinition, ...]:
    """Turn a parsed ctest listing into test definitions, in the order ctest lists them.

    ``program`` is ``argv[0]`` when it is an absolute path, and ``working_dir``
    comes from the ``WORKING_DIRECTORY`` property. ``build_dir`` is the base for
    a relative working directory and for relative file names in backtraces;
    CMake writes those as absolute paths. A test with no ``command`` has no
    ``argv`` and no ``program``.

    Raises:
        CMakeToolError: The listing lacks a field ``ctest`` promises or a
            field has the wrong type.
    """
    try:
        listing = Fields(doc)
        trace = listing.optional_object("backtraceGraph")
        return tuple(
            _test(item, Fields(trace) if trace is not None else None, roots, build_dir)
            for item in listing.objects("tests")
        )
    except FieldError as exc:
        raise CMakeToolError(f"ctest listing: {exc}") from exc


def _test(item: Fields, graph: Fields | None, roots: PathRoots, build_dir: str) -> TestDefinition:
    """One test of the listing.

    Raises:
        FieldError: A field is missing or has the wrong type.
    """
    properties: dict[str, object] = {}
    for entry in item.objects("properties"):
        properties[entry.string("name")] = entry.value("value")
    command = item.value("command")
    argv = None if command is None else item.strings("command")
    working = properties.get("WORKING_DIRECTORY")
    node = item.optional_int("backtrace")
    if node is not None and graph is None:
        raise FieldError(
            f"test {item.string('name')!r} has a backtrace but the listing has no graph"
        )
    return TestDefinition(
        name=item.string("name"),
        config=item.optional_string("config"),
        argv=argv,
        program=roots.rooted(argv[0]) if argv and argv[0].startswith("/") else None,
        working_dir=roots.rooted(working, base=build_dir) if isinstance(working, str) else None,
        defined_at=backtrace(graph, node, roots, base=build_dir) if graph is not None else (),
        properties=properties,
    )
