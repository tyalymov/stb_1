"""The ``core.tests`` plugin: where a test is defined and which target it runs.

``core.actions`` makes one ``test`` action per test that ran, with its runs and
whether it passed, but ties it to nothing. This plugin ties each test action to
the ``add_test`` line and to the target whose program it runs, so the critical
path of a test session can name the target and ``core.schedule`` can see that
the test waited for the link of its program. It reads the actions, the
``belongs_to`` and ``defined_in`` edges and the test listing of ``ctx.run``
(what ``ctest --show-only=json-v1`` prints). It writes ``defined_in``, ``reads``
and ``belongs_to`` edges and the ``core.tests`` section.

Example: the project of :mod:`longpole.plugins.core_actions` with a custom
command that generates version.h. The parts that matter here:

    src/CMakeLists.txt
        add_executable(app main.c ${CMAKE_CURRENT_BINARY_DIR}/version.h)
        enable_testing()
        add_test(NAME app_runs COMMAND app)        # line 11

    ctest --test-dir build

Before the plugin, the graph has the test action, and the run has the test
listing. ``@6890...`` is the File API id of the ``src`` directory, shortened:

    test:app_runs  passed
    `-- test:1  /tmp/lp-demo2/build/app  256 ms, exit 0

    listing: app_runs  program build:app  defined at source:CMakeLists.txt:11 add_test
    target app::@6890...  artifacts: build:app

After it, three edges:

    test:app_runs  --defined_in-->  file:source:CMakeLists.txt
        measured: "the test listing puts add_test at CMakeLists.txt:11"
    file:build:app  --reads-->  test:app_runs
        matched: "test app_runs runs app"
    test:app_runs  --belongs_to-->  target:app::@6890...
        matched: "test app_runs runs app, an artifact of app::@6890..."

and the ``core.tests`` section, as ``report.json`` holds it:

    "core.tests": {"version": 1, "data": {
        "count": 1, "failed": 0, "total_ms": 256,
        "slowest": [{"name": "app_runs", "target": "app",
                     "defined_at": {"file": {"root": "source", "path": "CMakeLists.txt"},
                                    "line": 11, "command": "add_test"},
                     "runs": 1, "total_ms": 256, "passed": true, "result": 0}],
        "failures": [], "not_run": []}}

which ``longpole export`` draws as (table rules left out):

    tests: 1 ran, 256 ms in total

    slowest tests
    name        time  runs  result  target  defined at
    app_runs  256 ms     1  passed  app     /private/tmp/lp-demo2/src/CMakeLists.txt:11

The rules behind it:

* Both edges come from the test listing. ``defined_in`` is measured: CMake
  records the ``add_test`` call.
* A test belongs to a target, and reads its file, when its program is the
  artifact of a target; that is a match. A test that runs a script or a system
  tool gets neither edge. Command lines are not looked at: ``program`` is what
  the listing says ``argv[0]`` is.
* A test that ran but is not in the listing gives a warning and no edge.
* The section is written from the graph: how many tests ran, which failed,
  which were slowest and which the listing has but no session ran. A test that
  ran with ``--repeat`` adds up its runs and passes or fails by the last one.
  ``not_run`` is empty when the run has no test session, since then no test
  was meant to run.
"""

from __future__ import annotations

from dataclasses import dataclass

from longpole import __version__
from longpole.graphtypes import ActionNode, Reason, TargetNode
from longpole.paths import RootedPath
from longpole.plugins.api import PLUGIN_API_VERSION, AnalyzeContext
from longpole.run import Frame, TestDefinition

ID = "core.tests"

SECTION_VERSION = 1
"""Format version of the section data, described in ``docs/report-format.md``."""


@dataclass(frozen=True, kw_only=True)
class TestResult:
    """One test that ran.

    Attributes:
        name: The test name.
        target: Name of the target whose program it runs, if the graph ties it to one.
        defined_at: The ``add_test`` call, if the graph has it.
        runs: How many times it ran; more than 1 with ``--repeat``.
        total_ms: Durations of all runs added up.
        passed: Whether the last run exited with 0; ``None`` when its status is unknown.
        result: Exit status of the last run, or ``None``.
    """

    __test__ = False  # not a pytest class, whatever its name says

    name: str
    target: str | None
    defined_at: Frame | None
    runs: int
    total_ms: int
    passed: bool | None
    result: int | None


@dataclass(frozen=True, kw_only=True)
class TestsData:
    """The data of the ``core.tests`` section.

    Attributes:
        count: Tests that ran.
        failed: Tests whose last run did not pass.
        total_ms: Every run of every test added up.
        slowest: Tests by total time, longest first, at most ``--top``.
        failures: Failed tests, slowest first, at most ``--top``.
        not_run: Names of tests in the listing that no session ran, at most
            ``--top``. Empty when the run has no test session, since then no
            test was meant to run.
    """

    __test__ = False  # not a pytest class, whatever its name says

    count: int
    failed: int
    total_ms: int
    slowest: tuple[TestResult, ...]
    failures: tuple[TestResult, ...]
    not_run: tuple[str, ...]


class CoreTests:
    """Plugin that ties test actions to the graph and writes the ``core.tests`` section.

    Attributes:
        id: Plugin id.
        version: longpole's own version.
        api_version: Plugin API this plugin was written for.
    """

    id = ID
    version = __version__
    api_version = PLUGIN_API_VERSION
    reads: tuple[str, ...] = ("action", "target", "belongs_to", "defined_in")
    writes: tuple[str, ...] = (
        "file",
        "target",
        "reads",
        "belongs_to",
        "defined_in",
        "section:core.tests",
    )

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        """Tie the test actions to the graph, then write the section from what the graph holds."""
        warnings = _tie_tests(ctx)
        _write_section(ctx)
        return warnings


def _tie_tests(ctx: AnalyzeContext) -> tuple[str, ...]:
    """Tie each test action to its ``add_test`` line and to the target whose program it runs."""
    definitions: dict[str, TestDefinition] = {}
    for definition in ctx.run.tests:
        definitions.setdefault(definition.name, definition)
    owners: dict[RootedPath, list[str]] = {}
    for node in ctx.run.targets.nodes:
        if not node.imported:
            for artifact in node.artifacts:
                owners.setdefault(artifact, []).append(node.id)
    warnings: list[str] = []
    for action in ctx.nodes("action"):
        if not isinstance(action, ActionNode) or action.kind != "test" or action.test is None:
            continue
        definition = definitions.get(action.test)
        if definition is None:
            warnings.append(f"test {action.test} ran but is not in the test listing")
            continue
        fact = f"test:{definition.name}"
        if definition.defined_at:
            frame = definition.defined_at[0]
            ctx.add_edge(
                "defined_in",
                action.id,
                ctx.file(frame.file),
                origin="measured",
                reason=Reason(
                    text=f"the test listing puts add_test at {frame.file.path}:{frame.line}",
                    facts=(fact,),
                    at=(frame,),
                ),
            )
        program = definition.program
        if program is None or program not in owners:
            continue
        ctx.add_edge(
            "reads",
            ctx.file(program),
            action.id,
            origin="matched",
            reason=Reason(
                text=f"test {definition.name} runs {program.path}",
                facts=(fact,),
                at=definition.defined_at[:1],
            ),
        )
        for fid in owners[program]:
            ctx.add_edge(
                "belongs_to",
                action.id,
                ctx.target(fid),
                origin="matched",
                reason=Reason(
                    text=f"test {definition.name} runs {program.path}, an artifact of {fid}",
                    facts=(fact, f"target:{fid}"),
                    at=definition.defined_at[:1],
                ),
            )
    return tuple(warnings)


def _write_section(ctx: AnalyzeContext) -> None:
    """Add up the test actions and list the tests that never ran."""
    run = ctx.run
    commands = {c.id: c for c in run.commands}
    names = {t.id: t.name for t in run.targets.nodes}
    targets = {t.id: t for t in ctx.nodes("target") if isinstance(t, TargetNode)}
    owners: dict[str, str] = {}
    for edge in ctx.edges("belongs_to"):
        target = targets.get(edge.target)
        if target is not None:
            owners.setdefault(edge.source, names.get(target.target, target.target))
    results: list[TestResult] = []
    for action in ctx.nodes("action"):
        if not isinstance(action, ActionNode) or action.kind != "test" or action.test is None:
            continue
        last = commands[action.commands[-1]]
        defined = [e.reason.at[0] for e in ctx.edges("defined_in", source=action.id) if e.reason.at]
        results.append(
            TestResult(
                name=action.test,
                target=owners.get(action.id),
                defined_at=defined[0] if defined else None,
                runs=len(action.commands),
                total_ms=sum(commands[c].duration_ms for c in action.commands),
                passed=action.passed,
                result=last.result,
            )
        )
    results.sort(key=lambda r: (-r.total_ms, r.name))
    ran = {r.name for r in results}
    has_session = any(s.kind == "test" for s in run.sessions)
    missing = sorted({t.name for t in run.tests} - ran) if has_session else []
    ctx.set_section(
        TestsData(
            count=len(results),
            failed=sum(1 for r in results if r.passed is False),
            total_ms=sum(r.total_ms for r in results),
            slowest=tuple(results[: ctx.top]),
            failures=tuple([r for r in results if r.passed is False][: ctx.top]),
            not_run=tuple(missing[: ctx.top]),
        ),
        version=SECTION_VERSION,
    )


PLUGIN = CoreTests()
"""The core.tests plugin."""
