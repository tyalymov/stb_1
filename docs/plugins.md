# Writing a plugin

longpole records what CMake writes with `longpole capture`, the callback,
which is core code. What it recorded goes through four stages: assemble,
enrich, analyze and export. The `analyze` command runs the first three in
memory and writes the report. The `export` command runs the last one. Every
piece of work in the stages is done by a plugin. The built-in plugins
(`core.*`) and the plugins other packages install have the same rights and go
through the same checks. The `clang`
plugin is a worked example that lives in this repository: see
[plugins/clang.md](plugins/clang.md).

The project is pre-alpha. The only API this page promises is what
`longpole.plugins.api` defines, and the model types it names:
`longpole.enriched`, `longpole.run`, `longpole.report`, `longpole.paths`,
`longpole.model.Manifest` (in `CaptureInput.manifest`),
`longpole.model.BuildHeader` (in `Report.header`) and
`longpole.errors.PluginError`, which context methods raise.
Everything else may change.

## What a plugin is

A plugin is an object, not a class, with these attributes:

| Attribute | Meaning |
|-----------|---------|
| `id` | A dotted name that matches `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*`, for example `acme.slow`. |
| `version` | The plugin's own version, a string. |
| `api_version` | `1`. It must equal `PLUGIN_API_VERSION` in `longpole.plugins.api`. longpole checks this when it loads the plugin. |
| `requires` | A tuple of ids of plugins that must be selected with this one and run before it. It can be empty. |

A plugin takes part in a stage by having a method with the name of the stage:
`assemble`, `enrich`, `analyze` or `export`. All hooks are optional;
use the ones you need. A hook gets one context object and returns a tuple of
warning strings, empty if there are none.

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

A requirement means one of two things, depending on the command.

If the required plugin has a hook in a stage the command runs, the requirement
is inside the command: the required plugin must be selected too, and it runs
first. If it is missing, the command stops and names both plugins. Remove
`core.files` from the selection, and `analyze` stops:

```console
$ longpole analyze --plugins "core.*,-core.files"
ERROR: plugin core.custom requires core.files, which is installed but not selected; select it in --plugins
```

If the required plugin has no hook in the stages the command runs, the
requirement is on the command's input. The required plugin must have done its
part before, so the input must record it as `ok`. Whether it is selected now
makes no difference, since it does nothing here. The report carries the plugin
statuses of `analyze`, so `export` sees what `analyze` did. Analyze without
`core.timeline`, and `export` skips the Perfetto trace:

```console
$ longpole analyze --plugins "core.*,-core.timeline"
$ longpole export --plugins core.perfetto --perfetto trace.json
ERROR: core.perfetto skipped in export: needs core.timeline, which has no record in an earlier stage
```

A skipped plugin makes the command exit with 1; the other plugins still run.

Plugins run in dependency order. A plugin that requires another one runs after
it. When two plugins are free to run, the one with the smaller id goes first.
A cycle in `requires` is a refusal.

Each command has its own `--plugins`, and a plugin runs only in the commands
where it is selected. Give `analyze` and `export` the same list, for example
`--plugins "core.*,acme.slow"`. In `export` a plugin can be selected alone:
`--plugins acme.slow` draws only its section.

## The stages and their contexts

Each hook gets a frozen context object. The context knows which plugin it was
made for, so a plugin cannot write as another plugin. Every context class is in
`longpole.plugins.api`, with a docstring for each field and method.

### No capture hook

CMake calls `longpole capture` after each configure, build, install, workflow
and ctest run, and it copies what CMake wrote into the store. That is core
code, and no plugin runs there; a plugin reads what was stored from assemble
on. When a plugin needs to store something CMake does not write, such as
Ninja's `.ninja_log` or the statistics of a distributed build, a capture hook
can come back as an extension of the plugin API.

### Assemble

Assemble reads the operations of one pass from the store and builds the run
in memory. `AssembleContext` has:

- `captures`: a tuple of `CaptureInput`, one per operation of the pass, each
  with `kind`, `operation` and `manifest`. `operation.path` is the operation's
  folder, with CMake's snippets at the top as the callback stored them, and
  `operation.key_dir` is the folder of its configure key, which holds the
  content file (`docs/store-format.md`).
- `tree`: the build directory, CMake version and generator of the pass.
- `roots`: the path roots, fixed before any plugin runs.
- `records()`: the sessions, targets, commands and tests. Only `core.cmake` sets
  them. A plugin that needs command ids requires `core.cmake` and reads them
  here. It returns `None` if no plugin set them.
- `set_ext(data)`: write this plugin's entry under `ext` of the run.
- `attach(file, kind=..., command=...)`: point the run at a file in the
  folder of an operation of the pass, or the content file of its key. Nothing
  is copied. It returns the attachment id, `<plugin id>/<n>`. Any other file,
  a manifest, or an unknown command is a `ValueError`.

### Enrich

Enrich builds the execution graph over the run, in memory. `EnrichContext` has:

- `run`: the run, read-only, and `roots`: the path roots as assemble knew them.
- `add_node(node)`: add an `ActionNode`, or a `PluginNode` whose `type` is
  `<plugin id>.<name>` and whose `id` starts with `<type>:`.
- `file(path)` and `target(fileapi_id)`: the id of a file or target node; the
  node is made if it is new.
- `add_edge(type, source, target, origin=..., reason=...)`: add an edge.
- `set_ext(node_or_edge, data)` and `ext(node_or_edge)`: write this plugin's
  entry, and read every plugin's entries.
- `node(id)`, `nodes(type)` and `edges(type, source=, target=)`: read the
  graph, including what earlier plugins added.
- `attachments(kind)` and `attachment_path(id)`: the run's attachments, and
  where an attachment's file is.

### Analyze

Analyze reads the graph enrich built and writes one section of `report.json`.
`AnalyzeContext` has:

- `run`: the run, read-only, as enrich saw it: sessions, targets, commands,
  tests and `ext`. `top`: how many entries a "slowest ..." list should hold
  (`--top`).
- `node(id)`, `nodes(type)`, `edges(...)`, `ext(element)` and `command(id)`:
  read the graph and the commands. The graph is read-only here.
- `section(plugin_id)`: the section an earlier analyzer wrote, or `None`.
  Require that plugin if you rely on it.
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
`target_edge:<n>`, `test:<name>`, `session:<kind>` or `attachment:<id>`. There
is one edge for each (type, source, target). longpole records which plugin
made a node or edge in its `by` field. The tables and the rules for ids are in
[enriched-format.md](enriched-format.md); they are not repeated here.

If a plugin adds something the graph refuses, such as a node type without the
plugin's prefix, the plugin has failed.

## ext

A plugin keeps its own data in `ext[<plugin id>]`: on the run in assemble, and
on nodes and edges in enrich. A plugin cannot write another plugin's key,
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

- It drops everything the plugin wrote. In assemble that means records, `ext`
  and attachments. In enrich it is nodes, edges and `ext`, removed before the
  next plugin runs. In analyze it is the section. In export it is the text.
- It marks the plugin `failed`. Plugins that require it, directly or not, are
  marked `skipped`. The other plugins go on.
- `analyze` still writes the report, with the statuses in `plugins`. The exit
  code is 1 if any plugin failed or was skipped.

A plugin that failed or was skipped in a stage is not called in the later
stages of `analyze`, and the plugins that require it are skipped there too. The
report gives it one status, from the first stage that did not end `ok`. In
`export`, a plugin that requires one that is not recorded `ok` in the report is
skipped.

Some errors stop the whole command before anything is written: a plugin that
cannot be imported, a wrong `api_version`, a missing attribute, a class where an
object belongs, an `id` that is not the entry point name, or a requirement that
is not selected.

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
    requires = ("core.actions",)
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
way it finds an installed package. `plugin_source()` makes a small assemble
plugin for probes.

Then drive the command line through `longpole.cli.main([...])` with `tmp_path`
and `capsys`. Build a store with `tests/support/captures.py`: `sample_pass`
records a configure, a build and a test run through the real capture code. A
hand-made run is in `tests/support/runs.py` (`run_of`, `command`, `target`),
and a report in `tests/support/reports.py`.
Use the `cmake` and `slow` marks for tests that run a real build. The pattern to
copy is
`tests/test_enrich.py::test_third_party_plugins_add_to_the_graph_and_a_refused_one_leaves_nothing`.

For a package outside this repository, install it into the same environment as
longpole and call `main([...])` the same way. The `dist-info` trick works there
too.

## See also

- [plugins/clang.md](plugins/clang.md): a plugin from this repository, with its
  section documented.
- [store-format.md](store-format.md) and [run-format.md](run-format.md): what
  capture and assemble write.
- [enriched-format.md](enriched-format.md): the graph, its ids, and the edge rules.
- [report-format.md](report-format.md): the report envelope and its sections.
