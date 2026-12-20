"""``longpole enable``: switch CMake's instrumentation on for a build tree.

CMake records a build when a query file sits in
``<build>/.cmake/instrumentation/v1/query/``. This command writes one query
file there, naming ``longpole capture`` as the callback, and nothing else:
no change to the project, no wrapper around the build. CMake calls the
callback after each configure, build, install, workflow and ctest run, and
the callback stores the capture.

The command also plants a File API query, so the next configure answers
with the target graph the critical path needs. A tree that was configured
before the query existed has
to be configured once more, since the launcher that records each step is
written into the build system at generate time; ``analyze`` says so when
it meets such a capture.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from longpole import output
from longpole.cmake import fileapi, tooling
from longpole.commands.options import (
    DEFAULT_PLUGIN_MASKS,
    DEFAULT_STORE,
    Output,
    PluginMasks,
    StorePath,
)
from longpole.errors import CMakeToolError, UsageError
from longpole.model import DataVersion
from longpole.plugins import engine
from longpole.plugins.api import CAPTURE

log = logging.getLogger(__name__)

HOOKS = ("postGenerate", "postCMakeBuild", "postCMakeInstall", "postCMakeWorkflow", "postCTest")
"""Every hook for work done through cmake and ctest themselves.

preBuild and postBuild fire when ninja or make is run directly; the generator is
CMake's implementation detail here, so they are left out. The CMake module
registers the same list."""


@dataclass(frozen=True, kw_only=True)
class EnableResult:
    """What the command did, for the text and JSON reports.

    Attributes:
        query: Path of the query file written.
        callback: Command line CMake will capture.
        file_api_query: File API query file written next to it.
    """

    query: Path
    callback: str
    file_api_query: Path


def enable(
    build_dir: Path,
    /,
    *,
    store: StorePath = DEFAULT_STORE,
    plugins: PluginMasks = DEFAULT_PLUGIN_MASKS,
    label: tuple[str, ...] = (),
    output_format: Output = "text",
) -> int:
    """Switch CMake instrumentation on for a build tree.

    Write the query file that makes CMake record every step and call
    'longpole capture' afterwards, and ask the File API for the target
    graph. The store, the plugin masks and any labels are written into the
    callback, so every capture it records goes there and carries them.
    Nothing in the project changes. 'longpole disable' undoes it.

    The query is written for the CMake that configured the tree, or for the
    cmake on PATH when the tree is not configured yet. Run enable again after
    configuring the tree with another CMake.

    Args:
        build_dir: Build tree to instrument; may not exist yet.
        store: Store the callback writes to.
        plugins: Plugins the callback runs, as comma-separated glob masks.
        label: Label every recorded capture; may be repeated.
        output_format: text, or json for a program.

    Raises:
        UsageError: A plugin mask is malformed or selects no capture plugin, or a
            label or the store path has a quote or a backslash in it, or the CMake module
            records the tree already.
        PluginError: A selected plugin cannot be loaded, or its requirements are not met.
        OSError: A query directory cannot be created or written.
    """
    engine.select(plugins, CAPTURE)
    if module_records(build_dir):
        raise UsageError(
            f"the CMake module records {build_dir}; a second callback would store every hook "
            "twice. Configure with -DLONGPOLE=OFF to use 'longpole enable' instead"
        )
    result = write_query(build_dir, labels=label, store=store, plugins=plugins)
    output.result(result, output_format, text=lambda r: f"enabled: {r.query}")
    return 0


def write_query(
    build_dir: Path,
    *,
    store: Path,
    plugins: str = DEFAULT_PLUGIN_MASKS,
    labels: tuple[str, ...] = (),
) -> EnableResult:
    """Write the query file for a build tree.

    The CMake that configured the tree (``CMAKE_COMMAND`` in its
    ``CMakeCache.txt``) is asked which data version it writes, so the query
    asks for exactly that (a newer minor than the reader knows is ignored
    whole). A tree with no cache yet is asked of the ``cmake`` on PATH. A
    cmake that cannot run, or one older than 4.3, is a warning, not an
    error: the file is written for data version 1.0 and starts working as
    soon as a CMake that knows the API builds the tree. Writing the same
    file again is harmless. The File API query is planted as well.

    Raises:
        UsageError: The store path or a label has a quote or a backslash in it.
        OSError: A directory cannot be created or a file written.
    """
    data_version = _requested_data_version(build_dir)
    callback = callback_command(store=store, plugins=plugins, labels=labels)
    query = query_location(build_dir)
    query.parent.mkdir(parents=True, exist_ok=True)
    document = query_document(data_version, callback)
    query.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    log.info("wrote %s", query)

    file_api_query = fileapi.write_query(build_dir)
    return EnableResult(query=query, callback=callback, file_api_query=file_api_query)


def _requested_data_version(build_dir: Path) -> DataVersion:
    """The data version to ask for: what the tree's CMake writes, or 1.0 when it cannot say.

    The CMake that configured the tree reads the query. It ignores a query
    for a newer minor than it knows, so that CMake is the one asked. A tree
    with no cache yet is asked of the ``cmake`` on PATH, which most likely
    configures it. A cmake that cannot run, or one older than 4.3, is
    a warning, not an error: the query is written anyway and starts working
    as soon as a CMake that knows the API builds the tree.
    """
    # A cache whose cmake is gone gets 1.0, which every CMake from 4.3 reads;
    # asking the cmake on PATH instead could pick a minor the tree's CMake ignores.
    cmake = tooling.read_cache(build_dir).cmake_command or Path("cmake")
    try:
        info = tooling.describe(cmake)
    except CMakeToolError as exc:
        log.warning("%s; the query asks for data version 1.0 and its options only", exc)
        return DataVersion(major=1, minor=0)
    if info.data_version is None:
        log.warning(
            "%s is %s, older than 4.3: it has no instrumentation API and will record "
            "nothing; the query waits for a newer cmake",
            cmake,
            info.version,
        )
        return DataVersion(major=1, minor=0)
    return info.data_version


def module_records(build_dir: Path) -> bool:
    """Whether the CMake module registered a callback for this build tree.

    The module calls ``cmake_instrumentation()``, so CMake keeps its query in
    ``query/generated/``; a query whose callback passes ``--module-protocol``
    is ours. A file that is not valid JSON is not ours either.
    """
    generated = query_location(build_dir).parent / "generated"
    for path in sorted(generated.glob("*.json")):
        try:
            callbacks = json.loads(path.read_text(encoding="utf-8")).get("callbacks", [])
        except (OSError, ValueError, AttributeError):
            continue
        if any(isinstance(c, str) and "capture --module-protocol" in c for c in callbacks):
            return True
    return False


def query_location(build_dir: Path) -> Path:
    """Where our query file goes."""
    return build_dir / ".cmake" / "instrumentation" / "v1" / "query" / "longpole.json"


def query_options(data_version: DataVersion) -> list[str]:
    """Every option a CMake that writes this data version accepts.

    CMake fails the configure on an option it does not know, so the list is
    chosen by the same data version the query asks for. The CDash options
    are left out: they only matter to a dashboard submission.
    """
    options = ["staticSystemInformation", "dynamicSystemInformation", "trace"]
    if data_version.minor >= 1:  # CMake 4.4
        options += ["captureOutput", "compileTrace"]
    if data_version.minor >= 2:  # CMake 4.5
        options.append("processMetrics")
    return options


def query_document(data_version: DataVersion, callback: str) -> dict[str, object]:
    """The query file's content.

    The requested minor matches what the consulted CMake writes: a query
    asking for a newer minor than the CMake knows is silently ignored by it,
    and an older one still gets the newest data anyway.
    """
    options = query_options(data_version)
    return {
        "version": {"major": data_version.major, "minor": data_version.minor},
        "hooks": list(HOOKS),
        "callbacks": [callback],
        "options": options,
    }


def callback_command(
    *, store: Path, plugins: str = DEFAULT_PLUGIN_MASKS, labels: tuple[str, ...] = ()
) -> str:
    """The command line CMake runs at each hook.

    The command is ``longpole capture``, resolved on the PATH of whatever
    runs ``cmake``; an IDE or runner whose PATH lacks it gets a bare ``no
    such file or directory`` from CMake and records nothing. The store, the
    plugin masks and the labels go on the command line, since the callback
    gets nothing else from the shell that enabled recording; the store is
    made absolute for the same reason. The masks are joined with ``=``
    because a list may start with ``-``, which the parser would otherwise
    take for an option; they need no quotes, since a mask has no space or
    quote in it. A quote in the store path or a label would end the quoting
    early, so it is refused; so is a backslash, which CMake drops from the line.

    Raises:
        UsageError: The store path or a label has a quote or a backslash in it.
    """
    for value in (str(store), *labels):
        if '"' in value or "\\" in value:
            raise UsageError(
                f"{value!r}: a quote or a backslash cannot go into the callback command line"
            )
    command = f'longpole capture --store "{store.resolve()}" --plugins={plugins}'
    for label in labels:
        command += f' --label "{label}"'
    return command
