# Writing a plugin

longpole records what CMake writes with `longpole capture`, the callback.
The `analyze` command reads what was recorded for one build into a run,
builds the execution graph over it, analyses the graph and writes the
report. All of that is the core, and it runs every time. A plugin takes part
in two stages ([graph.md](graph.md#stages) shows all of them):

1. Enrich. The `analyze` command calls it between the graph and the
   analysis. A plugin adds to the graph what it knows of the run: nodes,
   edges and attributes of the model, notes and its own `ext` data.
2. Export. In the `export` command, a plugin gets the stored report. Today
   an export hook cannot do useful work: see [Export](#export).

A plugin fills the model and nothing else. It has no node or edge types of
its own and writes no section of the report. What it adds changes the core's
analysis: an edge a plugin adds can make an action wait for another, and so
change the critical path. The `clang` plugin is a worked example that lives in
this repository: see [plugins/clang.md](plugins/clang.md).

The project is pre-alpha. The only API this page promises is what
`longpole.plugins.api` defines, and the model types it names:
`longpole.graphtypes`, `longpole.run`, `longpole.report`, `longpole.paths`,
`longpole.model.BuildHeader` (in `Run.header` and `Report.header`) and
`longpole.errors.PluginError`, which context methods raise.
Everything else may change.

## What a plugin is

A plugin is an object, not a class, with these attributes:

| Attribute | Meaning |
|-----------|---------|
| `id` | A dotted name that matches `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*`, for example `acme.slow`. |
| `version` | The plugin's own version, a string. |
| `api_version` | `1`. It must equal `PLUGIN_API_VERSION` in `longpole.plugins.api`. longpole checks this when it loads the plugin. |
| `formats` | With the `export` hook, optional: a tuple of the formats the plugin draws. See [Formats](#formats). |

A plugin takes part in a stage by having a method with the name of the stage:
`enrich` or `export`. Both hooks are optional; use the ones you need. A hook
gets one context object and returns a tuple of warning strings, empty if there
are none.

## Register the plugin

A package registers a plugin in the entry point group `longpole.plugins`.
The entry point name is the plugin id. It must point at the plugin object:

```toml
[project.entry-points."longpole.plugins"]
"acme.slow" = "acme_longpole:PLUGIN"
```

Rules:

- The module must hold an object, such as `PLUGIN = Slow()`, not a class.
- The `id` of the object must be equal to the entry point name.
- The ids `core` and `core.*` are reserved for the built-in exporters. An
  entry point with such a name is ignored, with a warning.
- An entry point whose name is not a valid id is ignored, with a warning.
- If two packages claim one id, longpole refuses to load it. This matters
  only when a mask selects that id.

Install the package into the environment that holds longpole. For example:

```console
$ uv tool install git+https://github.com/tyalymov/longpole --with acme-longpole
$ pipx inject longpole acme-longpole
```

## Select plugins

`analyze` and `export` take `--plugins`, a comma-separated list of glob
masks. The default is empty: no plugin runs, only the core. The masks are
read from left to right. A mask adds the plugins it matches. A mask that
starts with `-` removes the plugins it matches from what was added so far.
For example, `acme.*,-acme.slow` selects every `acme.` plugin except
`acme.slow`. Write `--plugins=MASKS` when the list starts with `-`.

Masks choose only among plugins outside the core. The core always runs, and
the built-in exporters `core.terminal`, `core.markdown` and `core.perfetto`
are always there for `export`. So a mask that names the core is refused
before anything runs:

```console
$ longpole analyze --plugins 'core.*,clang'
ERROR: --plugins 'core.*,clang': mask 'core.*' matches only built-in ids (core, core.*), which are always on; --plugins chooses only plugins outside the core
```

A mask that matches no installed plugin is not an error. longpole imports
only the plugins that a mask selects. A package that is installed and not
selected costs nothing.

Each command has its own `--plugins`, and a plugin runs only in the commands
where it is selected. `analyze` runs the `enrich` hook of each selected
plugin. When `analyze` prints the report for a terminal, it also runs their
`export` hooks for `terminal`. `export` runs their `export` hooks.

## The stages and their contexts

Each hook gets a context object. The context knows which plugin it was made
for, so a plugin cannot write as another plugin. Every context class is in
`longpole.plugins.api`, with a docstring for each method. What the run and
the graph hold is in [graph.md](graph.md).

### No capture hook

CMake calls `longpole capture` after each configure, build, install, workflow
and ctest run, and it copies what CMake wrote into the store. That is core
code, and no plugin runs there. Reading the stored files of a build into the
run is core code as well, so a plugin starts from the run. When a plugin
needs to store something CMake does not write, such as Ninja's `.ninja_log`
or the statistics of a distributed build, a capture hook can come back as an
extension of the plugin API.

### Enrich

The core builds the graph from the run first. Then each selected plugin with
the `enrich` hook is called once, in id order, with an `EnrichContext`. It
reads what the core and the plugins before it added, and adds its own part.
The core's analysis runs after the last plugin. So a plugin sees no
`waited_for` edges, and the schedule takes the edges of every plugin into
account when it adds them.

The context reads the run and the graph, and writes to the graph as the
plugin:

| Call | What it does | Refused with `PluginError` when |
|------|--------------|----------------------------------|
| `plugin_id` | The id of the plugin the context was made for. | |
| `run` | The run: header, path roots, sessions, targets, commands and tests. | |
| `command(id)` | One command of the run. | Never; an unknown id raises `KeyError`. |
| `node(id)` | The node with the id, or `None`. | |
| `nodes(type)` | The nodes of one type, in the order they were added. | The type is not a node type of the model. |
| `edges(type, source=, target=)` | The edges of one type, from or to one node if given. | The type is not an edge type of the model. |
| `ext(node_or_edge, plugin_id)` | A copy of the entry of one plugin, this one or another, in the `ext` of a node or an edge, or `None`. | Never; an unknown node or edge raises `KeyError`. |
| `add_node(node)` | Adds an `ActionNode` or a `ResourceNode`. | The node is of another type or its id is taken. A field of an action has a value the model does not have; its id does not start with its kind; it has no commands or names one the run does not have. A resource id is not `resource:<name>`, or its capacity is not a whole number of at least 1 or `None`. |
| `file(path)` | The id of the node of a file; the node is made, with its size and `generated` from the run, if it is new. | The path is not a `RootedPath` with a known root. |
| `target(fileapi_id)` | The id of the node of a target; the node is made if it is new. | The run has no target with the File API id. |
| `add_edge(type, source, target, origin=..., reason=..., kind=None)` | Adds an edge ([What a plugin writes](#what-a-plugin-writes)). | The type is `waited_for`. An end is not a node, or the type or its ends are not in the model. A `reads` edge has no `kind`, or another edge has one. The origin is unknown. The reason has no facts, or a fact does not lead into the run. The edge already exists. |
| `set_action(id, outcome=, placement=, phases=)` | Sets what is given of an action's outcome, placement and phases; the rest stays. | No action has the id, or a value is not one the model allows, such as a phase name that repeats or a negative duration. |
| `set_note(node_or_edge, note)` | Replaces the note of a node or an edge; `None` clears it. | The node or edge does not exist, or the note is not text or `None`. |
| `set_ext(node_or_edge, data)` | Replaces this plugin's entry in the `ext` of a node or an edge ([ext](#ext)). | The node or edge does not exist, or `data` is not a dict with text keys that JSON can hold. |

A refused call changes nothing. The plugin may catch the `PluginError` and go
on; if it does not, the plugin fails ([When a plugin fails](#when-a-plugin-fails)).
A plugin that adds a `waited_for` edge gets:

```text
plugin acme.slow added a waited_for edge; the schedule derives the waits after the plugins
```

Nodes and edges are frozen, and `ext()` gives a copy. So a plugin may change
what it gets, and the graph stays as it was. `run` and `command()` give the run
itself, not a copy. Every plugin gets the same run, and longpole does not roll
back a change to it when a plugin fails. So a plugin must not change the run.
Most of it is frozen, but two dicts are not: `Command.extra` and
`TestDefinition.properties`. Do not change them or the values in them.

`run.roots` classify a path by its text and never ask the file system, so
root paths with them. A compile command's `trace` is the path of its compile
trace in the store, or `None`. Open the file yourself; a prune may have
removed it since `analyze` read the store
([graph.md](graph.md#compile-traces)).

### Export

Export reads `report.json` and nothing else. `ExportContext` has:

- `report`, `format` and `rows`. `rows` is how many rows a table may have, or
  `None` for all. longpole lowers it and calls the plugins again when a
  Markdown document must fit a size limit.
- `section(id)`: a section of the report, or `None`.
- `render(section, text)`: for `terminal` and `markdown`, give the text of one
  section. The report must have that section, and only one plugin may draw it.
- `write(text)`: for `perfetto`, write the whole document. One plugin writes it.

An export hook cannot do useful work yet. The built-in exporters always run,
and they draw every section of the report and write the Perfetto document.
Plugins write no sections, so the report has no section that is left for a
plugin to draw. Each section and the document take one plugin only. So when a
plugin draws a section or writes the document, it clashes with a built-in
exporter, and whichever of the two runs second in id order fails.
Here the plugin `acme.draw` draws `core.summary` for the terminal:

```console
$ longpole export --plugins acme.draw
ERROR: core.terminal failed in export: PluginError: plugin core.terminal drew section core.summary, which acme.draw already drew
```

Nothing that `core.terminal` drew is kept, so the other sections show as
generic trees, and the command exits with 1. Only a report edited by hand can
have a section that no built-in exporter draws.

## What a plugin writes

A plugin adds to the graph and never removes anything. It uses the node and
edge types of the model only, as [graph.md](graph.md) gives them:

- action and resource nodes through `add_node()`, and file and target nodes
  through `file()` and `target()`;
- edges of every type but `waited_for`, between nodes of the types the
  [table of edges](graph.md#edges) gives; the graph refuses any other end;
- an action's `outcome`, `placement` and `phases`, for what the commands do
  not show, such as a cache hit or remote execution;
- the `note` of any node or edge, and its own entry in the `ext` of any node
  or edge.

It cannot change any other field of a node or an edge, write the `ext` entry
of another plugin, add waits, or write a section of the report.

An edge has an `origin`: `measured`, `matched` or `modeled`. It has a
`Reason(text, facts, at)`. The `facts` must not be empty, and each one must
point at something in the run: `command:<id>`, `target:<id>`,
`target_edge:<n>`, `test:<name>` or `session:<kind>`. A `reads` edge has a
`kind`: `explicit`, `discovered`, `order_only` or `tool`. There is one edge
for each (type, source, target). [graph.md](graph.md) has the tables of
nodes and edges and the rules for ids.

The graph steps of the core add files and edges only for the actions they
made. A plugin that adds actions of its own adds their files and edges
itself.

## ext

Every node and edge has an `ext` mapping, keyed by plugin id. A plugin keeps
its own data there: `set_ext()` writes its entry, and `ext()` reads the entry
of any plugin. The data must be JSON. longpole itself never reads `ext`, and
nothing writes the graph out yet. So today the entries serve the plugin itself
and the plugins that run after it in the same `analyze`.

## Formats

The export formats are fixed: `terminal`, `markdown` and `perfetto`. The first
two are lists of sections. `perfetto` is one document. A plugin cannot add a
format.

A plugin may have an attribute `formats`, a tuple such as
`("terminal", "markdown")`. The export stage calls the plugin only for those
formats, and only they count toward its exit code. Without `formats`, the
plugin is called for every format, and it must return early for those it does
not draw.

A section that no plugin draws is shown as a generic key and value tree.

## When a plugin fails

A hook fails when it raises, when it calls `sys.exit`, or when it returns
anything other than a tuple of strings. A call of the context that is refused
raises `PluginError`, so it fails the plugin unless the plugin catches it.
longpole then does this:

- It drops everything the plugin wrote. In enrich, the plugin wrote to a copy
  of the graph, and `analyze` keeps the copy only when the hook ends without
  an error. So the plugins after it and the analysis run as if it had not
  been selected. In export it drops the text the plugin drew.
- It marks the plugin `failed`, with the error, and the other plugins go on.
- `analyze` still writes the report, with the statuses in `plugins`.
- The command exits with 1.

Here the plugin `acme.bad` adds a `reads` edge from `version.h` to the
compile of `main.c`, with no facts in its reason:

```console
$ longpole analyze --plugins acme.bad
ERROR: acme.bad failed in enrich: PluginError: acme.bad added edge reads file:build:version.h -> compile:app::@6890427a1f51a3e7e1df:source:main.c with no facts in its reason
longpole: wrote .longpole/2026-12-23_22-16-30.0707_5ec3bc/reports/2026-12-23_22-16-30.845/report.json: 6 sections, 1 plugin not ok
longpole: acme.bad failed: PluginError: acme.bad added edge reads file:build:version.h -> compile:app::@6890427a1f51a3e7e1df:source:main.c with no facts in its reason
```

The correct call names the compile command as its fact. `Reason` is in
`longpole.graphtypes` and `RootedPath` in `longpole.paths`:

```python
ctx.add_edge(
    "reads",
    ctx.file(RootedPath(root="build", path="version.h")),
    "compile:app::@6890427a1f51a3e7e1df:source:main.c",
    origin="measured",
    reason=Reason(text="main.c includes version.h", facts=("command:build:7",)),
    kind="discovered",
)
```

With that edge, the schedule's file rule makes the compile of `main.c` wait
for the custom command that wrote `version.h`.

An error in the core is no plugin failure. It is a bug of longpole: `analyze`
stops, writes no report and exits with 1 ([graph.md](graph.md#warnings-and-failures)).

Export runs every selected exporter that draws the format, in id order. It
does not check how the enrich plugins ended. The report is finished, so an
exporter that needs a section the report does not have fails and names the
section. For a report that lacks `core.timeline`, such as one edited by hand,
`export` cannot draw the Perfetto trace:

```console
$ longpole export --perfetto trace.json
ERROR: core.perfetto failed in export: PluginError: the report has no core.timeline section in a known version
longpole: no export plugin wrote the perfetto document; nothing written
```

These errors stop the whole command before any plugin runs:

- a mask that names the core ([Select plugins](#select-plugins));
- a plugin that cannot be imported;
- a wrong `api_version` or a missing attribute;
- a class where an object belongs;
- an `id` that is not the entry point name.

## Keep imports cheap

longpole imports every selected plugin, even in a stage where it has no
hook. At module level import only the standard library,
`longpole.plugins.api` and the model modules. Import `rich`, `networkx` and
your own heavy dependencies inside the hook. A plugin must not import another
plugin.

The helper modules the built-in plugins share, `longpole.tables`,
`longpole.markdown` and `longpole.jsonfields.load_dataclass`, are not part of
the promised API and may change before 1.0.

A test can check the import in a fresh interpreter, as
`tests/test_clang_plugin.py::test_importing_the_plugin_stays_cheap` does for
`clang`:

```console
$ python -I -c "import sys, acme_longpole; sys.exit(1 if {'networkx', 'rich'} & set(sys.modules) else 0)"
```

## A complete example

`acme.slow` flags the slow compiles. Its enrich hook adds up the time of the
commands of each compile action and stores it in `ext` for other plugins to
read. A compile over 20 ms gets a note, and a warning that lands in the
plugin's status in the report. It reads the `action` nodes, which the core
makes before any plugin runs.

```python
from __future__ import annotations

from longpole.graphtypes import ActionNode
from longpole.plugins.api import EnrichContext

ID = "acme.slow"
LIMIT_MS = 20


class Slow:
    id = ID
    version = "0.1"
    api_version = 1

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        duration = {command.id: command.duration_ms for command in ctx.run.commands}
        warnings: list[str] = []
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                ms = sum(duration[c] for c in node.commands)
                ctx.set_ext(node.id, {"ms": ms})
                if ms > LIMIT_MS:
                    ctx.set_note(node.id, f"over {LIMIT_MS} ms")
                    warnings.append(f"{node.id} took {ms} ms")
        return tuple(warnings)


PLUGIN = Slow()
```

Register it as `"acme.slow" = "acme_longpole:PLUGIN"`, install the package, and
select it:

```console
$ longpole analyze --plugins acme.slow
```

The test `tests/test_plugin_guide.py` runs this code, so the example stays
correct.

## Testing a plugin

In this repository, `tests/support/plugins.py` has `install_plugin(root,
monkeypatch, plugin_id=..., source=...)`. It writes a module and a `dist-info`
directory onto `sys.path`, so `importlib.metadata` finds the entry point the
way it finds an installed package. `plugin_source()` makes a small enrich
plugin for probes. `Probe` is an enrich plugin made in the test itself,
whose hook runs a function the test gives.

Then drive the command line through `longpole.cli.main([...])` with `tmp_path`
and `capsys`. Build a store with `tests/support/captures.py`: `sample_pass`
records a configure, a build and a test run through the real capture code. A
hand-made run is in `tests/support/runs.py` (`run_of`, `command`, `target`),
and `analysed(run, plugin)` runs the core and the plugin over it and gives
the graph. A report is in `tests/support/reports.py`. Use the `cmake` and
`slow` marks for tests that run a real build. The pattern to copy is
`tests/test_analyze.py::test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing`.

For a package outside this repository, install it into the same environment as
longpole and call `main([...])` the same way. The `dist-info` trick works there
too.

## See also

- [plugins/clang.md](plugins/clang.md): a plugin from this repository.
- [store-format.md](store-format.md): what capture writes.
- [graph.md](graph.md): the stages, the run and the graph, their ids, and the
  edge rules.
- [report-format.md](report-format.md): the report envelope and its sections.
