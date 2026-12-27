from __future__ import annotations

from longpole.cmake.fileapi import BacktraceGraph, backtrace, read_graph
from longpole.jsonfields import Fields, Json
from longpole.paths import PathRoots
from longpole.run import TestDefinition


def tests_from_listing(
    doc: Json, roots: PathRoots, *, build_dir: str
) -> tuple[TestDefinition, ...]:
    """In the order ctest lists them. ``build_dir`` is the base for a relative working directory.

    A test with no ``command`` has no ``argv`` and no ``program``.
    """
    listing = Fields(doc)
    graph = read_graph(listing)
    return tuple(_test(item, graph, roots, build_dir) for item in listing.objects("tests"))


def _test(
    item: Fields, graph: BacktraceGraph | None, roots: PathRoots, build_dir: str
) -> TestDefinition:
    properties: dict[str, object] = {}
    for entry in item.objects("properties"):
        properties[entry.string("name")] = entry.value("value")
    command = item.value("command")
    argv = None if command is None else item.strings("command")
    working = properties.get("WORKING_DIRECTORY")
    return TestDefinition(
        name=item.string("name"),
        config=item.optional_string("config"),
        argv=argv,
        program=roots.rooted(argv[0]) if argv and argv[0].startswith("/") else None,
        working_dir=roots.rooted(working, base=build_dir) if isinstance(working, str) else None,
        defined_at=backtrace(
            graph, item, roots, base=build_dir, owner_name=f"test {item.string('name')!r}"
        ),
        properties=properties,
    )
