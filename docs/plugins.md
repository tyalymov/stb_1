# Writing a plugin

longpole records what CMake writes with `longpole capture`, the callback,
which is core code. The `analyze` command reads what was recorded for one
build into a run, which is core code too. Then plugins run in two stages:

1. Analyze. In the `analyze` command, plugins build the execution graph over
   the run in memory and write their sections of the report.
2. Export. In the `export` command, plugins draw the report for a terminal,
   a Markdown document or Perfetto.

The built-in plugins (`core.*`) and the plugins other packages install have
the same rights and go through the same checks. The `clang` plugin is a worked
example that lives in this repository: see [plugins/clang.md](plugins/clang.md).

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
| `reads`, `writes` | With the `analyze` hook: tuples of the data types the plugin reads and writes. Either can be empty. See [Reads and writes](#reads-and-writes). |
| `formats` | With the `export` hook, optional: a tuple of the formats the plugin draws. See [Formats](#formats). |

A plugin takes part in a stage by having a method with the name of the stage:
`analyze` or `export`. Both hooks are optional; use the ones you need. A hook
gets one context object and returns a tuple of warning strings, empty if there
are none. A plugin without the `analyze` hook needs no `reads` or `writes`,
and longpole ignores them if it has them.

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
- The ids `core` and `core.*` are reserved for built-in plugins. An entry
  point with such a name is ignored, with a warning.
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
masks. The masks are read from left to right. A mask adds the plugins it
matches. A mask that starts with `-` removes the plugins it matches from what
was added so far. The default is `core.*`. For example,
`core.*,-core.sizes,acme.*` selects the built-ins except `core.sizes`, and
every `acme.` plugin.

longpole imports only the plugins that a mask selects. A package that is
installed and not selected costs nothing.

In `analyze`, each type that a selected plugin reads must have a selected
writer ([Reads and writes](#reads-and-writes)). If it has none, `analyze`
stops before any plugin runs, and names the plugin and the type
([Refusals](#refusals) has an example). `export` checks nothing of the kind
([When a plugin fails](#when-a-plugin-fails)).

Each command has its own `--plugins`, and a plugin runs only in the commands
where it is selected. Give `analyze` and `export` the same list, for example
`--plugins "core.*,acme.slow"`. In `export` a plugin can be selected alone:
`--plugins acme.slow` draws only its section.

## Reads and writes

A plugin with the `analyze` hook declares the data it reads and writes in two
tuples of data types. With them longpole orders the plugins and checks a
selection before anything runs. When a plugin fails, they say which plugins
read what it wrote and must be skipped.

### Data types

| Data type | What it is |
|-----------|------------|
| `action`, `file`, `target` | The core node types. |
| `belongs_to`, `writes`, `reads`, `artifact_of`, `defined_in`, `waited_for` | The core edge types. |
| `<plugin id>.<name>` | A node or edge type of a plugin, such as `clang.header`. Node types and edge types share one set of names. |
| `section:<plugin id>` | The section of a plugin in the report. |
| `ext:<plugin id>` | The `ext` entries of a plugin on nodes and edges. |

The run (`ctx.run`, `ctx.command()`) and `ctx.top` are always there, so a
plugin does not declare them.

A plugin may read any data type. It may write the core types, its own
`<plugin id>.<name>` types, its own `section:<plugin id>` and its own
`ext:<plugin id>`, and nothing else. Several plugins may write one core type:
`core.execution_graph` makes `file` nodes, and so does any plugin that calls
`ctx.file()`. When
the ids of two selected plugins nest, as `acme` and `acme.b`, the types
`acme.b.<name>` belong to `acme.b`, and `acme` may not write them.

### Order

In `analyze`, every plugin that writes a type runs before every plugin that
reads it. A plugin may read what it writes itself, and that is not a cycle.
When several plugins are free to run, the one with the smallest id goes
first. A plugin without the `analyze` hook has no place in this order.
[graph.md](graph.md#core-plugins) lists what each core plugin reads and
writes, in the order they run.

`core.execution_graph` builds the graph from `ctx.run` alone and reads nothing. No
plugin has to run before it, and no plugin can make a cycle with it. A plugin
that reads core types and writes core types runs after `core.execution_graph` and
before the core analyzers that read what it writes. A plugin that reads
`file` and writes `belongs_to`, for example, runs between `core.execution_graph` and
`core.schedule`.

A cycle with core analyzers is still possible. It happens when a plugin reads
data that a core analyzer makes from a type the plugin writes. `core.schedule`
reads `action`, `file`, `target`, `belongs_to`, `reads` and `writes`, and
writes `waited_for`. `core.critical_path` and `core.timeline` read
`waited_for`. The other core analyzers write only their sections. So a
plugin makes a cycle in two cases:

- It reads `waited_for`, `section:core.critical_path` or
  `section:core.timeline`, and writes a type that `core.schedule` reads. For
  a plugin that reads `waited_for` and writes `belongs_to`, `analyze` says:
  `plugins read each other's data in a cycle: acme writes belongs_to, which core.schedule reads; core.schedule writes waited_for, which acme reads`.
- It reads the section of a core analyzer and writes a type that analyzer
  reads, such as `section:core.tests` and `defined_in`.
  [graph.md](graph.md#core-plugins) lists what each analyzer reads.

To avoid the cycle, add to the graph from what `core.execution_graph` made, or put what
the plugin adds in its own `<plugin id>.<name>` types.

### Refusals

`analyze` checks the declarations of the whole selection before any plugin
runs. If a check fails, the command prints the first problem it found, writes
no report and exits with 1. The messages:

- Two selected plugins have one id:
  `plugin ids must be unique; given more than once: acme.slow`.
- A declaration is not a tuple of strings:
  `plugin acme.slow has no reads tuple of strings`.
- A declared name is not a data type, here a typo for `action`:
  `plugin acme.slow: reads holds "actions", which is not a data type`.
- A plugin declares a type it may not write:
  `plugin acme.slow declares writes "section:core.summary"; a plugin writes core types and its own acme.slow.*, section:acme.slow and ext:acme.slow only`.
- A plugin declares a type of a selected plugin whose id extends its own
  ([Data types](#data-types)):
  `plugin acme declares writes "acme.b.t", which belongs to plugin acme.b`.
- A selected plugin reads a type that no selected plugin writes. Here
  `core.schedule`, the only writer of the waits, is left out:

  ```console
  $ longpole analyze --plugins "core.*,-core.schedule"
  ERROR: plugin core.critical_path reads "waited_for", which no selected plugin writes
  ```

- The plugins read each other's data in a cycle. The message names each link
  and its type:
  `plugins read each other's data in a cycle: acme.a writes acme.a.x, which acme.b reads; acme.b writes acme.b.y, which acme.a reads`.

### Which calls read and write

At run time the context holds the plugin to its declarations. Every call but
`run`, `top` and `command()` reads or writes one data type. If the plugin did
not declare that type, the call raises `PluginError` before it changes
anything, and the plugin fails even if it catches the error:

```text
plugin acme.slow reads "file", which is not in its reads
```

| Call | What it does | Counts as |
|------|--------------|-----------|
| `run` | The run: header, path roots, sessions, targets, commands and tests. A plugin must not change it. | Nothing: the run is always there. |
| `top` | How many entries a "slowest ..." list should hold (`--top`). | Nothing. |
| `command(id)` | One command of the run. | Nothing. |
| `node(id)` | The node with the id, or `None`. | A read of the type the id names, also when no node has the id. |
| `nodes(type)` | The nodes of one type. | A read of `type`. |
| `edges(type, source=, target=)` | The edges of one type, from or to one node if given. | A read of `type`. The nodes at the ends are not read. |
| `ext(node_or_edge, plugin_id)` | The entry of one plugin, this one or another, in the `ext` of a node or an edge, or `None`. | A read of `ext:<plugin_id>`. The type of the node or edge must be in `reads` or `writes`. |
| `section(plugin_id)` | The section an earlier plugin wrote, or `None`. | A read of `section:<plugin_id>`. |
| `add_node(node)` | Adds an `ActionNode`, or a `PluginNode` whose `type` is `<plugin id>.<name>` and whose `id` starts with `<type>:`. | A write of the type of the node: `action` for an `ActionNode`. |
| `file(path)` | The id of the node of a file; the node is made if it is new. | A write of `file`, also when the node exists. |
| `target(fileapi_id)` | The id of the node of a target; the node is made if it is new. | A write of `target`, also when the node exists. |
| `add_edge(type, source, target, origin=..., reason=...)` | Adds an edge ([The graph](#the-graph)). | A write of `type`. The types of both end nodes must be in `reads` or `writes`. |
| `set_ext(node_or_edge, data)` | Writes this plugin's entry in the `ext` of a node or an edge ([ext](#ext)). | A write of `ext:<own id>`. The type of the node or edge must be in `reads` or `writes`. |
| `set_section(data, version=...)` | Writes this plugin's one section, once. `data` is a dataclass or plain JSON. | A write of `section:<own id>`. |

The reads see what earlier plugins and this one added. A read of the graph,
of `ext` or of a section gives a copy: a plugin may change what it gets, and
the graph and the report do not change.

`run` and `command()` give the run itself, not a copy. Every plugin gets the
same run, and longpole does not roll back a change to it when a plugin fails.
So a plugin must not change the run. Most of it is frozen, but two dicts are
not: `Command.extra` and `TestDefinition.properties`. Do not change them or
the values in them.

Whether `file()` or `target()` makes a node depends on the plugins that ran
before, and a declaration must not depend on that. So both calls are always
writes, and a plugin that reads `file` runs after every plugin that can make
a file node. `tests/test_ctx_file_is_a_write.py` shows both rules.

The type of a node follows from its id (see [graph.md](graph.md#ids)), so
`node()`, `ext()`, `set_ext()` and `add_edge()` check the type of a node even
when no node has the id yet, and their outcome does not depend on the
plugins that ran before. `node()` needs the type in `reads` and refuses with
the message above. The other three accept a type in `reads` or `writes`, and
their message names the type to declare:

```text
plugin acme.slow uses node "file:source:a.c" of type file; declare "file" in its reads or writes
```

A write does not allow a read. A plugin that reads back what it wrote must
declare the type in `reads` as well. For example, `clang` adds `clang.includes`
edges with entries in `ext:clang`, then reads them back to rank the headers, so
both types are in its `reads` and in its `writes`.

A plugin that declares its own section in `writes` must write it. If it ends
without one, it fails:

```text
plugin acme.slow declares section:acme.slow in writes but wrote no section
```

## The stages and their contexts

Each hook gets a frozen context object. The context knows which plugin it was
made for, so a plugin cannot write as another plugin. Every context class is in
`longpole.plugins.api`, with a docstring for each field and method. What the
run and the graph hold is in [graph.md](graph.md).

### No capture hook

CMake calls `longpole capture` after each configure, build, install, workflow
and ctest run, and it copies what CMake wrote into the store. That is core
code, and no plugin runs there. Reading the stored files of a build into the
run is core code as well, so a plugin starts from the run. When a plugin
needs to store something CMake does not write, such as Ninja's `.ninja_log`
or the statistics of a distributed build, a capture hook can come back as an
extension of the plugin API.

### Analyze

Analyze builds the execution graph over the run, in memory, and writes
`report.json`. Each plugin with the `analyze` hook is called once, in the
order of the data it declares. It reads what earlier plugins added to the
graph, adds its own part, and writes its one section. The calls of
`AnalyzeContext` are in the table under
[Which calls read and write](#which-calls-read-and-write).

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
- `section(plugin_id)`: a section of the report, or `None`.
- `render(section, text)`: for `terminal` and `markdown`, give the text of one
  section. The report must have that section, and only one plugin may draw it.
- `write(text)`: for `perfetto`, write the whole document. One plugin writes it.

## The graph

A plugin may add an edge of a core type, also from or to a node of its own.
The core plugins skip an end whose type is not the one the
[table of core edges](graph.md#edges) gives. The one exception is
`core.schedule`: an action that reads such a node waits for the actions that
write it.

An edge has an `origin`: `measured`, `matched` or `modeled`. It has a
`Reason(text, facts, at)`. The `facts` must not be empty, and each one must
point at something in the run: `command:<id>`, `target:<id>`,
`target_edge:<n>`, `test:<name>` or `session:<kind>`. There is one edge for
each (type, source, target). [graph.md](graph.md) has the tables of nodes and
edges and the rules for ids.

If a plugin adds something the graph refuses, such as an edge without facts
or a node whose id already exists, the plugin has failed.

## ext

Every node and edge has an `ext` mapping, keyed by plugin id. A plugin keeps
data of its own there for other plugins to read: `set_ext()` writes its
entry, and `ext()` reads the entry of any plugin. The data must be JSON.

## Formats

The export formats are fixed: `terminal`, `markdown` and `perfetto`. The first
two are lists of sections. `perfetto` is one document. A plugin cannot add a
format.

A plugin may have an attribute `formats`, a tuple such as
`("terminal", "markdown")`. The export stage calls the plugin only for those
formats, and only they count toward its exit code. Without `formats`, the
plugin is called for every format, and it must return early for those it does
not draw.

A section that no plugin draws is shown as a generic key and value tree. The
display order is the core sections first, then the others sorted by id.

## Section versions

The `version` you give to `set_section` is the version of the section's `data`.
It is not the version of the plugin. Raise it when the shape of the data
changes in a way old readers cannot use. An exporter that does not know a
version should draw nothing and return a warning. The section is then shown as
the generic tree. The `clang` plugin does this.

Document the shape of your section yourself, as
[plugins/clang.md](plugins/clang.md) does. The report format has only the
envelope: [report-format.md](report-format.md).

## When a plugin fails

A hook fails when it raises, when it calls `sys.exit`, or when it returns
anything other than a tuple of strings. In analyze it also fails when it made
a call outside its declarations, or declared its section and wrote none
([Which calls read and write](#which-calls-read-and-write)). longpole then
does this:

- It drops everything the plugin wrote. In analyze it is nodes, edges,
  `ext` and the section, removed before the next plugin runs. In export it is
  the text.
- It marks the plugin `failed`, and the other plugins go on.
- `analyze` still writes the report, with the statuses in `plugins`.
- The command exits with 1, as it does when a plugin is skipped.

In analyze, a plugin that reads a type the failed plugin writes does not run
and is marked `skipped`. A skipped plugin writes nothing, so a reader of what
it writes is skipped too, and so on down the chain. A type is missing when one
of its writers failed or was skipped, even if another writer of it ended
`ok`. The message names the type, the plugin that did not write it, and the
plugin whose failure started the chain. If `core.schedule` fails,
`core.critical_path` and `core.timeline` are skipped with:

```text
needs "waited_for" from core.schedule, which failed
```

Say `acme.b` reads `acme.a.n` and `acme.c` reads `acme.b.n`. If `acme.a`
fails, `acme.b` is skipped with a message like the one above, and `acme.c`
with:

```text
needs "acme.b.n" from acme.b, which was skipped because acme.a failed
```

When several types a plugin reads are missing, the message names the first
of them in its `reads`.

Export has no order of data, and nothing in it is skipped. It does not check
how the analyze plugins ended, and runs every selected exporter that draws
the format, in id order. The report is finished, so an exporter that needs a
section the report does not have cannot wait for it: it fails and names the
section. Analyze without `core.timeline`, and `export` cannot draw the
Perfetto trace:

```console
$ longpole analyze --plugins "core.*,-core.timeline"
$ longpole export --plugins core.perfetto --perfetto trace.json
ERROR: core.perfetto failed in export: PluginError: the report has no core.timeline section in a known version
```

These errors stop the whole command before anything is written:

- a plugin that cannot be imported;
- a wrong `api_version` or a missing attribute;
- a class where an object belongs;
- an `id` that is not the entry point name;
- a [refusal](#refusals) of the declarations.

## Keep imports cheap

longpole imports every selected plugin, even in a stage where it has no
hook. At module level import only the standard library,
`longpole.plugins.api` and the model modules. Import `rich`, `networkx` and
your own heavy dependencies inside the hook, as `clang` imports its renderer
inside `export`. A plugin must not import another plugin.

The helper modules the built-in plugins share, `longpole.tables`,
`longpole.markdown` and `longpole.jsonfields.load_dataclass`, are not part of
the promised API and may change before 1.0.

A test can check the import in a fresh interpreter, as
`tests/test_clang_plugin.py::test_importing_the_plugin_stays_cheap` does:

```console
$ python -I -c "import sys, acme_longpole; sys.exit(1 if {'networkx', 'rich'} & set(sys.modules) else 0)"
```

## A complete example

`acme.slow` finds the slowest compiles. Analyze adds up the time of the
commands of each compile action, stores it in `ext` for other plugins to read,
ranks the compiles and writes a section. It reads `action` nodes and writes
`ext:acme.slow` and `section:acme.slow`, so it runs after `core.execution_graph`, the
writer of the actions. Export draws the section as plain text for the terminal
and for Markdown.

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from longpole.graphtypes import ActionNode
from longpole.plugins.api import AnalyzeContext, ExportContext

ID = "acme.slow"
SECTION_VERSION = 1


@dataclass(frozen=True)
class SlowCompile:
    action: str
    ms: int


@dataclass(frozen=True)
class SlowSection:
    compiles: tuple[SlowCompile, ...]


class Slow:
    id = ID
    version = "0.1"
    api_version = 1
    reads = ("action",)
    writes = ("ext:acme.slow", "section:acme.slow")
    formats = ("terminal", "markdown")

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        duration = {command.id: command.duration_ms for command in ctx.run.commands}
        found: list[SlowCompile] = []
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                ms = sum(duration[c] for c in node.commands)
                ctx.set_ext(node.id, {"ms": ms})
                found.append(SlowCompile(action=node.id, ms=ms))
        found.sort(key=lambda item: (-item.ms, item.action))
        ctx.set_section(SlowSection(compiles=tuple(found[: ctx.top])), version=SECTION_VERSION)
        return ()

    def export(self, ctx: ExportContext) -> tuple[str, ...]:
        section = ctx.section(ID)
        if section is None:
            return ()
        if section.version != SECTION_VERSION:
            return (f"{ID}: section version {section.version} is not known, shown as a tree",)
        data: Any = section.data
        lines = ["Slowest compiles (acme.slow)"]
        for item in data["compiles"]:
            lines.append(f"  {item['ms']} ms  {item['action']}")
        ctx.render(ID, "\n".join(lines))
        return ()


PLUGIN = Slow()
```

Register it as `"acme.slow" = "acme_longpole:PLUGIN"`, install the package, and
give both commands the same list:

```console
$ longpole analyze --plugins "core.*,acme.slow"
$ longpole export --plugins "core.*,acme.slow"
```

The test `tests/test_plugin_guide.py` runs this code, so the example stays
correct.

## Testing a plugin

In this repository, `tests/support/plugins.py` has `install_plugin(root,
monkeypatch, plugin_id=..., source=...)`. It writes a module and a `dist-info`
directory onto `sys.path`, so `importlib.metadata` finds the entry point the
way it finds an installed package. `plugin_source()` makes a small analyze
plugin for probes. `Probe` is an analyze plugin made in the test itself,
whose hook runs a function the test gives.

Then drive the command line through `longpole.cli.main([...])` with `tmp_path`
and `capsys`. Build a store with `tests/support/captures.py`: `sample_pass`
records a configure, a build and a test run through the real capture code. A
hand-made run is in `tests/support/runs.py` (`run_of`, `command`, `target`),
and a report in `tests/support/reports.py`. Use the `cmake` and `slow` marks
for tests that run a real build. The pattern to copy is
`tests/test_analyze.py::test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing`.

For a package outside this repository, install it into the same environment as
longpole and call `main([...])` the same way. The `dist-info` trick works there
too.

## See also

- [plugins/clang.md](plugins/clang.md): a plugin from this repository, with its
  section documented.
- [store-format.md](store-format.md): what capture writes.
- [graph.md](graph.md): the run and the graph, their ids, and the edge rules.
- [report-format.md](report-format.md): the report envelope and its sections.
