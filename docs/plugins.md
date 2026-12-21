# Writing a plugin

longpole records what CMake writes with `longpole capture`, the callback,
which is core code. The `analyze` command reads what was recorded for one
build into a run, which is core code too. It then runs two stages over the
run in memory, enrich and analyze, and writes the report. The `export`
command runs the third stage, export. Every piece of work in the stages is
done by a plugin. The built-in plugins
(`core.*`) and the plugins other packages install have the same rights and go
through the same checks. The `clang`
plugin is a worked example that lives in this repository: see
[plugins/clang.md](plugins/clang.md).

The project is pre-alpha. The only API this page promises is what
`longpole.plugins.api` defines, and the model types it names:
`longpole.enriched`, `longpole.run`, `longpole.report`, `longpole.paths`,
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
| `reads`, `writes` | With the `enrich` or `analyze` hook: tuples of the data types the plugin reads and writes. Either can be empty. |

A plugin takes part in a stage by having a method with the name of the stage:
`enrich`, `analyze` or `export`. All hooks are optional;
use the ones you need. A hook gets one context object and returns a tuple of
warning strings, empty if there are none.

A data type is a core node type (`action`, `file`, `target`), a core edge
type (`belongs_to`, `writes`, `reads`, `artifact_of`, `defined_in`,
`waited_for`), a plugin's own type `<plugin id>.<name>`, a report section
`section:<plugin id>`, or a plugin's `ext` entries `ext:<plugin id>`. A
plugin may write core types and its own types, section and `ext`, and nothing
else. The run itself is always there and is not declared.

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

`analyze` and `export` take `--plugins`, a comma-separated list of glob masks. The masks are read from
left to right. A mask adds the plugins it matches. A mask that starts with
`-` removes the plugins it matches from what was added so far. The default
is `core.*`. For example, `core.*,-core.sizes,acme.*` selects the built-ins
except `core.sizes`, and every `acme.` plugin.

longpole imports only the plugins that a mask selects. A package that is
installed and not selected costs nothing.

In `analyze`, each type that a selected plugin reads must have a selected
writer. If it has none, `analyze` stops before any plugin runs, and names the
plugin and the type. Remove `core.files` from the selection, and `analyze`
stops:

```console
$ longpole analyze --plugins "core.*,-core.files"
ERROR: plugin core.schedule reads "writes", which no selected plugin writes
```

`export` does not check how the analyzers ended. It runs every selected
exporter that draws the format, in id order. The report is finished, so an
exporter that needs a section the report does not have fails, and says which
section. Analyze without `core.timeline`, and `export` cannot draw the
Perfetto trace:

```console
$ longpole analyze --plugins "core.*,-core.timeline"
$ longpole export --plugins core.perfetto --perfetto trace.json
ERROR: core.perfetto failed in export: PluginError: the report has no core.timeline section in a known version
```

A plugin that fails or is skipped makes the command exit with 1; the other
plugins still run.

In `analyze`, every writer of a type runs before every reader of that type.
A plugin may read what it writes itself. When two plugins are free to run, the
one with the smaller id goes first. Plugins that read each other's data in a
cycle are a refusal, and the message names the plugins and the types.

Each command has its own `--plugins`, and a plugin runs only in the commands
where it is selected. Give `analyze` and `export` the same list, for example
`--plugins "core.*,acme.slow"`. In `export` a plugin can be selected alone:
`--plugins acme.slow` draws only its section.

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

### Enrich

Enrich builds the execution graph over the run, in memory. `EnrichContext` has:

- `run`: the run, read-only, and `roots`: its path roots, which classify a
  path without asking the file system.
- `add_node(node)`: add an `ActionNode`, or a `PluginNode` whose `type` is
  `<plugin id>.<name>` and whose `id` starts with `<type>:`.
- `file(path)` and `target(fileapi_id)`: the id of a file or target node; the
  node is made if it is new.
- `add_edge(type, source, target, origin=..., reason=...)`: add an edge.
- `set_ext(node_or_edge, data)` and `ext(node_or_edge)`: write this plugin's
  entry, and read every plugin's entries.
- `node(id)`, `nodes(type)` and `edges(type, source=, target=)`: read the
  graph, including what earlier plugins added.

A compile command's `trace` is the path of its compile trace in the store, or
`None`. Open the file yourself; a prune may have removed it since `analyze`
read the store ([graph.md](graph.md#compile-traces)).

### Analyze

Analyze reads the graph enrich built and writes one section of `report.json`.
`AnalyzeContext` has:

- `run`: the run, read-only, as enrich saw it: header, sessions, targets,
  commands and tests. `top`: how many entries a "slowest ..." list should hold
  (`--top`).
- `node(id)`, `nodes(type)`, `edges(...)`, `ext(element)` and `command(id)`:
  read the graph and the commands. The graph is read-only here.
- `section(plugin_id)`: the section an earlier analyzer wrote, or `None`.
  Declare `section:<plugin id>` in `reads` if you rely on it.
- `set_section(data, version=...)`: write this plugin's one section. `data`
  is a dataclass or plain JSON. You can call it once.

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

Node types are `target`, `action` and `file` from the core, and your own
`<plugin id>.<name>`. Edge types are the core ones (`belongs_to`, `writes`,
`reads`, `artifact_of`, `defined_in`, `waited_for`) and your own
`<plugin id>.<name>`. A plugin may add an edge of a core type.

An edge has an `origin`: `measured`, `matched` or `modeled`. It has a
`Reason(text, facts, at)`. The `facts` must not be empty, and each one must
point at something in the run: `command:<id>`, `target:<id>`,
`target_edge:<n>`, `test:<name>` or `session:<kind>`. There is one edge for
each (type, source, target). The tables and the rules for ids are in
[graph.md](graph.md); they are not repeated here.

If a plugin adds something the graph refuses, such as a node type without the
plugin's prefix, the plugin has failed.

## ext

A plugin keeps its own data in `ext[<plugin id>]` on nodes and edges in
enrich. A plugin cannot write another plugin's key,
because the context writes for its own plugin only. The data must be JSON.
Every plugin can read all keys.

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
anything other than a tuple of strings. longpole then does this:

- It drops everything the plugin wrote. In enrich it is nodes, edges and
  `ext`, removed before the next plugin runs. In analyze it is the section.
  In export it is the text.
- It marks the plugin `failed`. A plugin that reads a type the failed plugin
  writes is marked `skipped`, and so is a reader of what a skipped plugin
  writes. The message names the type, its writer and the failure. The other
  plugins go on.
- `analyze` still writes the report, with the statuses in `plugins`. The exit
  code is 1 if any plugin failed or was skipped.

A plugin that failed or was skipped in enrich is not called in analyze. The
report gives it one status, from the first stage that did not end `ok`. In
`export` nothing is skipped: each exporter runs, and one that lacks the data it
needs fails.

Some errors stop the whole command before anything is written: a plugin that
cannot be imported, a wrong `api_version`, a missing attribute, a class where an
object belongs, an `id` that is not the entry point name, `reads` or `writes`
that are malformed or name a type the plugin may not write, a type that no
selected plugin writes, or a cycle.

## Keep imports cheap

longpole imports every selected plugin, even in a stage where it has no
hook. At module level import only the standard library,
`longpole.plugins.api` and the model modules. Import `rich`, `networkx` and
your own heavy dependencies inside the hook, as `clang` imports its renderer
inside `export`. A plugin must not import another
plugin.

The helper modules the built-in plugins share, `longpole.tables`,
`longpole.markdown` and `longpole.jsonfields.load_dataclass`, are not part of
the promised API and may change before 1.0.

A test can check the import in a fresh interpreter, as
`tests/test_clang_plugin.py::test_importing_the_plugin_stays_cheap` does:

```console
$ python -I -c "import sys, acme_longpole; sys.exit(1 if {'networkx', 'rich'} & set(sys.modules) else 0)"
```

## A complete example

`acme.slow` finds the slowest compiles. Enrich adds up the time of the commands
of each compile action and stores it in `ext`. Analyze ranks the compiles and
writes a section. Export draws the section as plain text for the terminal and
for Markdown.

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from longpole.enriched import ActionNode
from longpole.plugins.api import AnalyzeContext, EnrichContext, ExportContext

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
    reads = ("action", "ext:acme.slow")
    writes = ("ext:acme.slow", "section:acme.slow")
    formats = ("terminal", "markdown")

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        duration = {command.id: command.duration_ms for command in ctx.run.commands}
        for node in ctx.nodes("action"):
            if isinstance(node, ActionNode) and node.kind == "compile":
                ctx.set_ext(node.id, {"ms": sum(duration[c] for c in node.commands)})
        return ()

    def analyze(self, ctx: AnalyzeContext) -> tuple[str, ...]:
        found: list[SlowCompile] = []
        for node in ctx.nodes("action"):
            mine: Any = ctx.ext(node.id).get(ID)
            if mine is not None:
                found.append(SlowCompile(action=node.id, ms=mine["ms"]))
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
$ longpole export  --plugins "core.*,acme.slow"
```

The test `tests/test_plugin_guide.py` runs this code, so the example stays
correct.

## Testing a plugin

In this repository, `tests/support/plugins.py` has `install_plugin(root,
monkeypatch, plugin_id=..., source=...)`. It writes a module and a `dist-info`
directory onto `sys.path`, so `importlib.metadata` finds the entry point the
way it finds an installed package. `plugin_source()` makes a small enrich
plugin for probes.

Then drive the command line through `longpole.cli.main([...])` with `tmp_path`
and `capsys`. Build a store with `tests/support/captures.py`: `sample_pass`
records a configure, a build and a test run through the real capture code. A
hand-made run is in `tests/support/runs.py` (`run_of`, `command`, `target`),
and a report in `tests/support/reports.py`.
Use the `cmake` and `slow` marks for tests that run a real build. The pattern to
copy is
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
