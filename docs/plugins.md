# Writing a plugin

longpole records what CMake writes with `longpole capture`, the callback.
The `report` command reads what was recorded for one build and writes
`report.db`, a SQLite database. It writes the facts of the build first, then
the execution graph of the core, then the waits. All of that is the core, and it
runs every time. `report` calls the `enrich` method of each selected plugin
after the graph of the core and before the waits. A plugin adds to the graph
what it knows of the build: nodes, edges, attributes of the model, notes and
its own `ext` data.

A plugin fills the model and nothing else. It has no node or edge types of
its own. What it adds changes the waits: an edge a plugin adds can make an
action wait for another, and so change the critical path. The `clang` plugin
is a worked example that lives in this repository: see
[plugins/clang.md](plugins/clang.md).

The project is pre-alpha. The only API this page promises is what
`longpole.plugins.api` defines (`EnrichContext`, `Reason`,
`PLUGIN_API_VERSION`), the types it names (`RootedPath` and `PathRoots` in
`longpole.paths`, `PluginError` and `QueryError` in `longpole.errors`), and
the tables of `report.db` that a plugin reads. Everything else may change.

## What a plugin is

A plugin is an object, not a class, with these attributes:

| Attribute | Meaning |
|-----------|---------|
| `id` | A dotted name that matches `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*`, for example `acme.slow`. |
| `version` | The plugin's own version, a string. |
| `api_version` | `1`. It must equal `PLUGIN_API_VERSION` in `longpole.plugins.api`. longpole checks this when it loads the plugin. |

It also has a method `enrich`, the hook. The hook gets one `EnrichContext`
and returns a tuple of warning strings, empty if there are none. longpole
refuses to load an object without it.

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
- The ids `core` and `core.*` are reserved. An entry point with such a name
  is ignored, with a warning.
- An entry point whose name is not a valid id is ignored, with a warning.
- If two packages claim one id, longpole refuses to load it. This matters
  only when a mask selects that id.

Install the package into the environment that holds longpole. For example:

```console
$ uv tool install git+https://github.com/tyalymov/longpole --with acme-longpole
$ pipx inject longpole acme-longpole
```

## Select plugins

`report` takes `--plugins`, a list of glob masks. The README says how
longpole reads the masks and which masks it refuses
([README.md](../README.md#plugins)). The default selects no plugin. Masks
choose only among plugins outside the core.

A mask that matches no installed plugin is not an error. longpole imports
only the plugins that a mask selects. A package that is installed and not
selected costs nothing.

## When a plugin runs

### No capture hook

CMake calls `longpole capture` after each configure, build, install, workflow
and ctest run, and it copies what CMake wrote into the store. That is core
code, and no plugin runs there. Reading the stored files of a build and
writing its facts into `report.db` is core code as well, so a plugin starts
from the report. When a plugin needs to store something CMake does not write,
such as Ninja's `.ninja_log` or the statistics of a distributed build, a
capture hook may be added to the plugin API.

### Enrich

The core writes the facts and builds its graph first. Then the `enrich` hook
of each selected plugin is called once, in id order, with an
`EnrichContext`. It reads what the core and the plugins before it wrote, and
adds its own part. The waits come after the last plugin. So a plugin sees no
`waited_for` edges, and the schedule takes the edges of every plugin into
account when it adds them.

Before the hook runs, `report` writes the row of the plugin in the table
`plugins`, because the nodes and edges the plugin makes refer to it as
their author. Until the hook ends, the row says `failed` with the message
"did not finish". Then the row gets the real status, the time the hook
took in `elapsed_ms` and, for a failure, the error. The report is renamed
into place only when it is complete, so no reader sees the placeholder.

The context reads the report:

| Call | What it gives |
|------|---------------|
| `plugin_id` | The id of the plugin the context was made for. |
| `rows(sql, *params)` | The rows of one statement that only reads, such as a `SELECT`, each a tuple. `?` in `sql` takes the `params`. A statement that would write, end the transaction or open a savepoint raises `QueryError` and changes nothing. |
| `roots` | The `PathRoots` of the build: every spelling of the source directory and the build directory. `roots.rooted(path, base=...)` gives the `RootedPath` of a path by its text and never asks the file system. |
| `trace(command)` | The compile trace the store keeps for the command with this key, such as `build:3`, or `None`. Open the file yourself. |

Nodes and edges are rows of `nodes` and `edges`, and the calls that write
take and return their ids. Read the graph with SQL. The actions are in
`actions`, and their commands in `commands` (`commands.action_id`). The
files are in `files` with their paths in `paths`, and the kind of a read is
in `edge_reads` ([schema.md](schema.md)).

#### What a plugin writes

A plugin adds to the graph and never removes anything. It uses only the node
and edge types of the model ([graph.md](graph.md#the-graph)). It writes only
through the calls of the context below, and never gets the connection. The
schema refuses a wrong row, but it cannot tell a plugin's write from the
core's, so a plugin with the connection could change what the core
recorded. The calls:

| Call | What it does |
|------|--------------|
| `add_action(key, kind, commands)` | Adds an action of the commands with these keys, such as wrappers the core leaves out, and returns its id. |
| `add_resource(name, capacity=None)` | Adds the resource `resource:<name>`, held by at most `capacity` actions at once, and returns its id. |
| `file(path)` | Gives the id of the node of a file, a `RootedPath`. The node is made if it is new; it is `generated` when a command wrote the file or a target lists it as a generated source. |
| `target(fileapi_id)` | Gives the id of the node of a target. The core made one for every target. |
| `add_edge(type, source, target, origin=..., reason=..., kind=None)` | Adds an edge of any type but `waited_for` and returns its id. `reason` is a `Reason(text=..., facts=...)`, and a `reads` edge has a `kind`. |
| `set_action(node, outcome=, placement=, phases=)` | Sets what is given of an action's outcome, placement and phases, for what the commands do not show, such as a cache hit or remote execution. The rest stays. |
| `set_node_note(node, note)`, `set_edge_note(edge, note)` | Replace the note of a node or an edge; `None` clears it. |
| `set_node_ext(node, data)`, `set_edge_ext(edge, data)` | Replace this plugin's entry in the `ext` of a node or an edge ([ext](#ext)). |

A fact of a reason points at one row of the facts: `command:<key>`,
`target:<File API id>`, `target_edge:<target_edges.id>`, `test:<name>` (a
name only one test has) or `session:<kind>`.

The context records the plugin as the author of each node and edge it makes.
A plugin cannot change what the core recorded, write the `ext` entry of
another plugin, or add waits. Every call is atomic: it runs its statements
inside a savepoint of its own. When a call breaks a rule, of the schema or
one the context checks, the savepoint rolls back. The call then raises
`PluginError` that names the call, and the report is as it was before the
call. For example:

- `add_action`: no commands, a command the report does not have or that an
  action already has, commands of two sessions, a key that does not start
  with the kind, or a kind or a key the schema refuses.
- `add_resource`: a name that is taken, or a capacity under 1.
- `file`: the path is not a `RootedPath`, or an `external` path is relative.
- `target`: the report has no target with the File API id.
- `add_edge`: the type is `waited_for` or not in the model. An end is not a
  node, or the ends have the wrong types. A `reads` edge has no `kind`, or
  another edge has one. The origin is unknown. The reason has no facts, or a
  fact leads to no row or to several. The edge already exists.
- `set_action`: the node is no action, or a value is one the schema refuses,
  such as an unknown phase or a negative duration.
- `set_node_note`, `set_edge_note`: the node or edge does not exist, or the
  note is not text or `None`.
- `set_node_ext`, `set_edge_ext`: the node or edge does not exist, or `data`
  is not a dict with text keys that JSON can hold.

A refused call changes nothing. The plugin may catch the `PluginError` and go
on; if it does not, the plugin fails ([When a plugin fails](#when-a-plugin-fails)).
A plugin that adds a `waited_for` edge gets:

```text
plugin acme.slow: add_edge('waited_for', 1, 2) was refused: the schedule derives the waits after the plugins
```

## ext

Every node and edge can have `ext` entries, one per plugin, in the table
`ext`. A plugin keeps its own data there: `set_node_ext()` and
`set_edge_ext()` write its entry as a JSON object. Any plugin and any client
of `report.db` reads the entries with SQL, for example
`json_extract(data, '$.us')`. longpole itself never reads `ext`.

## When a plugin fails

A hook fails when it raises, when it calls `sys.exit`, or when it returns
anything other than a tuple of strings. A call of the context that is refused
raises `PluginError`, so it fails the plugin unless the plugin catches it.
longpole then does this:

- It drops everything the plugin wrote. The whole hook runs inside a
  savepoint, and `report` rolls it back to the state before the hook. So
  the plugins after it and the waits see the report as if it had not been
  selected. The check of the returned value runs inside the savepoint too,
  so a hook that returns something other than warnings leaves nothing.
- It marks the plugin `failed` in the table `plugins`, with the error as
  `<exception type>: <message>`, and the other plugins go on.
- `report` still writes the report.
- The command exits with 1.

Here the plugin `acme.bad` adds a `reads` edge from `hdr.h` to the compile of
`main.c` in the `codegen` test project, with no facts in its reason:

```console
$ longpole report store --plugins acme.bad
report.db
longpole: acme.bad failed: PluginError: plugin acme.bad: add_edge('reads', 8, 2) was refused: its reason is a Reason with at least one fact
```

The correct call names the compile command as its fact:

```python
[(compile_,)] = ctx.rows("SELECT action_id FROM commands WHERE key = ?", "build:3")
ctx.add_edge(
    "reads",
    ctx.file(RootedPath(root="build", path="hdr.h")),
    compile_,
    origin="measured",
    reason=Reason(text="main.c includes hdr.h", facts=("command:build:3",)),
    kind="discovered",
)
```

With that edge, the schedule's file rule makes the compile of `main.c` wait
for the custom command that wrote `hdr.h`.

An error in the core is no plugin failure. It is a bug of longpole: `report`
stops, leaves no report and exits with 1.

These errors stop the whole command before any plugin runs:

- a mask that names the core ([README.md](../README.md#plugins));
- a plugin that cannot be imported;
- a wrong `api_version` or a missing attribute;
- no `enrich` method;
- a class where an object belongs;
- an `id` that is not the entry point name.

## Imports

A plugin must not import another plugin.

## A complete example

`acme.slow` flags the slow compiles. Its enrich hook adds up the time of the
commands of each compile action and stores it in `ext` for other plugins and
clients to read. A compile over 20 ms gets a note, and a warning that lands
in the report's `warnings` with the plugin. It reads the `actions` and
`commands` that the core writes before any plugin runs.

```python
from __future__ import annotations

from longpole.plugins.api import EnrichContext

ID = "acme.slow"
LIMIT_MS = 20

COMPILES = """
SELECT n.id, n.key, SUM(c.duration_ms)
FROM actions a JOIN nodes n ON n.id = a.node_id
JOIN commands c ON c.action_id = a.node_id
WHERE a.kind = 'compile'
GROUP BY n.id, n.key
ORDER BY n.key
"""


class Slow:
    id = ID
    version = "0.1"
    api_version = 1

    def enrich(self, ctx: EnrichContext) -> tuple[str, ...]:
        warnings: list[str] = []
        for node, key, ms in ctx.rows(COMPILES):
            assert isinstance(node, int) and isinstance(ms, int)
            ctx.set_node_ext(node, {"ms": ms})
            if ms > LIMIT_MS:
                ctx.set_node_note(node, f"over {LIMIT_MS} ms")
                warnings.append(f"{key} took {ms} ms")
        return tuple(warnings)


PLUGIN = Slow()
```

Register it as `"acme.slow" = "acme_longpole:PLUGIN"`, install the package, and
select it:

```console
$ longpole report build/.longpole --plugins acme.slow
```

The test `tests/test_plugin_guide.py` runs this code, so the example stays
correct.

## Testing a plugin

In this repository, `tests/support/plugins.py` has `install_plugin(root,
monkeypatch, plugin_id=..., source=...)`. It writes a module and a `dist-info`
directory onto `sys.path`, so `importlib.metadata` finds the entry point the
way it finds an installed package. `plugin_source()` makes a small plugin
for probes. `Probe` is a plugin made in the test itself, whose hook runs a
function the test gives.

Then drive the command line through `longpole.cli.main([...])` with `tmp_path`
and `capsys`, and read `report.db` with `longpole.database`. Build a store
with `tests/support/captures.py`: `sample_pass` records a configure, a build
and a test run through the real capture code. A hand-made run is in
`tests/support/runs.py` (`run_of`, `command`, `target`), and
`longpole.pipeline.write_report(run, plugins, path)` writes its report with
the plugins; give it `tests.support.database.with_sessions(run)`. Use the
`cmake` and `slow` marks for tests that run a real build. The patterns to
copy are in `tests/test_report.py` and `tests/test_clang_plugin.py`.

For a package outside this repository, install it into the same environment as
longpole and call `main([...])` the same way. The `dist-info` trick works there
too.

## See also

- [plugins/clang.md](plugins/clang.md): a plugin from this repository.
- [store-format.md](store-format.md): what capture writes.
- [graph.md](graph.md): how the graph is made, its keys, and the edge rules.
- [schema.md](schema.md): the tables of `report.db`.
