# The report database

`longpole report` writes the report of one build to one SQLite file,
`report.db` in the current directory unless `--output` names another path.
The file holds the facts CMake recorded, the execution graph over them, the
plugins that ran and the warnings. This page describes its tables.

The tables are a public contract, the same as a file format. The schema has
one version for the whole database, kept in `meta.schema_version`. Until the
first release the version stays 1 when the schema changes, and longpole has
no migration code.

[`schema.sql`](../src/longpole/schema.sql) is the source of truth for every
column. Its comments sit inside
each `CREATE TABLE`, so SQLite keeps them in `sqlite_master`, and a client
can learn the schema from the report itself (see
[Reading the schema](#reading-the-schema)).

## Why SQLite

A report used to be a JSON file. A graph of a large build has a million
edges, and a client that wants one path through it had to read all of it.
SQLite was chosen for these reasons:

- Python has it in the standard library, and the `sqlite3` command line
  program is on almost every machine.
- A recursive common table expression follows a path through the graph in
  one query.
- A client joins any analysis to the graph and to the facts with `JOIN`.
- A million edges fit in tens of megabytes.

The other formats considered were JSON (node-link and JSON Lines), GraphML
and GEXF, DOT, JSON Graph Format, Parquet and Arrow, MessagePack and
Protocol Buffers.

Everything in longpole writes the report through the Python DB-API with
SQL that avoids what only SQLite has. The code that needs SQLite is in one module,
[`database.py`](../src/longpole/database.py). It switches on foreign keys
for each connection, opens transactions and savepoints, opens a report
read-only and holds the authorizer that lets a query only read. A change of
engine is a change of that module. The command line has no option to choose an engine,
because two engines would be two public formats. When the schema has
settled, a benchmark will compare SQLite with DuckDB on the usual queries
over a large real build, such as LLVM. If DuckDB is much faster, the report
moves to it whole.

## Reading a report

`longpole query` runs one SQL statement on a report and prints the rows:

```console
$ longpole report .longpole --output report.db
report.db
$ longpole query report.db "SELECT kind, operation FROM sessions"
kind       operation
configure  2026-12-26_09-29-15.0031_58af42/configure
build      2026-12-26_09-29-15.0031_58af42/build/2026-12-26_09-29-15.142
test       2026-12-26_09-29-15.0031_58af42/test/2026-12-26_09-29-15.456
```

`--output-format` is `table` (the default), `json` or `csv`. A statement
that starts with `-`, such as one that opens with a `--` comment, needs `--`
before it, or it reads as an option:

```console
$ longpole query report.db -- "$(cat tests/e2e/queries/critical_path.sql)"
```

`query` opens the report read-only, so it can never change it. SQLite
refuses every write to the file, and the connection may attach no other
database, so neither `ATTACH` nor `VACUUM INTO` can create a file. An
authorizer also refuses any statement that does more than read, before it
runs:

```console
$ longpole query report.db "DELETE FROM warnings"
ERROR: a query may only read; this one would change the report or the connection
```

`query` refuses a file that is not a report and a report of another schema
version. Any other SQLite client reads the file too.

### Reading the schema

Every lookup table describes its values, so a client can read the model from
the report:

```console
$ longpole query report.db "SELECT name, description FROM wait_causes ORDER BY id"
name      description
data      The waiter read a file the other action wrote.
order     The build tool ordered the waiter after the other action, as the target dependencies say.
session   The session ran the two one after another, as ctest without -j does.
resource  Both needed a resource the build had too little of. Nothing sets it yet.
```

The table definitions keep their comments:

```console
$ longpole query report.db "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'edge_waits'"
sql
CREATE TABLE edge_waits (
    -- Why the source of a waited_for edge waited. The report writer gives every waited_for edge
    -- one row.
    edge_id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL DEFAULT 'waited_for' CHECK (edge_type = 'waited_for'),
    cause TEXT NOT NULL REFERENCES wait_causes (name),
    FOREIGN KEY (edge_id, edge_type) REFERENCES edges (id, type)
)
```

`query` also allows the pragmas that describe the schema, such as
`SELECT name, type FROM pragma_table_info('files')`.

## Diagram

`A --> B` means that a column of A holds a key of B. A table indented under
another holds one of its lists, optional parts or subtypes, and refers to it
by `<table>_id` or `node_id`.

```text
meta                     one row: the schema version and the build of the report

edge_ends                which node types an edge type may join
  edge_type   --> edge_types.name
  source_type --> node_types.name
  target_type --> node_types.name

The facts of the build, as CMake recorded them:

root_spellings           every spelling of the source and build roots
paths                    every path, once, as a root and a path under it
hosts                    the machines the sessions ran on
sessions                 one per stored operation: configure, build, test, install
  host_id --> hosts
  session_labels           the labels the operation was stored with
commands                 one per instrumentation snippet
  session_id --> sessions, action_id --> actions
  working_dir_path_id, source_path_id --> paths
  command_args             the command line split into words, for display
  command_outputs          the files it wrote, with their sizes (path_id --> paths)
  command_metrics          its resource usage
  command_host_load        the memory and load of the machine around it
  command_extra            snippet fields this longpole does not know
backtraces               a CMake call stack
  frames                   its calls, innermost first (path_id --> paths)
target_facts             one per target of the File API reply
  defined_at_backtrace_id --> backtraces
  target_labels            its labels
  target_sources, target_artifacts   its files (path_id --> paths)
target_edges             a dependency between targets
  target_fact_id, dependency_fact_id --> target_facts
  backtrace_id --> backtraces
tests                    one per test of the test listing
  program_path_id, working_dir_path_id --> paths
  defined_at_backtrace_id --> backtraces
  test_args, test_properties

The execution graph over the facts. It copies no fact and refers to them instead:

plugins                  one per plugin chosen for the report, with how it ended
nodes                    every node: its type, a stable key, a note and its author
  plugin_id --> plugins (NULL: the core)
  actions                  an action node    (node_id, node_type) --> nodes (id, type)
    session_id --> sessions, test_id --> tests
    action_phases            time it spent in each phase
  files                    a file node       path_id --> paths
  targets                  a target node     target_fact_id --> target_facts
  resources                a resource node
edges                    every edge, so one recursive query walks the graph
  (source_id, source_type), (target_id, target_type) --> nodes (id, type)
  (type, source_type, target_type) --> edge_ends
  reason_backtrace_id --> backtraces, plugin_id --> plugins
  edge_reads               how the action read the file, for a reads edge
  edge_waits               why the action waited, for a waited_for edge
  edge_facts               the facts that make the edge true, each pointing at one row
                           of commands, target_facts, target_edges, tests or sessions
ext                      data of a plugin on one node or edge, a JSON object
  node_id --> nodes, edge_id --> edges, plugin_id --> plugins
warnings                 what longpole noticed while it wrote the report
  session_id --> sessions, plugin_id --> plugins

lookups                  the vocabulary of the model, one table per enumeration
```

## Conventions

- Every row has an integer surrogate key. Most tables have their own `id`
  column. A table that adds one row to a row of another table takes the id
  of that row as its primary key: `command_metrics`, `command_host_load`,
  the node subtypes, `edge_reads` and `edge_waits`.
- Nodes and commands also have a stable text key in a unique `key` column,
  so a client can compare two reports of one build. Examples are
  `compile:app::@6890427a1f51a3e7e1df:source:main.cpp` in `nodes.key` and
  `build:3` in `commands.key`.
- A list is a table with a `position` column that counts from 0, unique
  together with the row the list belongs to.
- A column that holds a value of an enumeration is `TEXT` and refers to the
  `name` of a lookup table. A query reads `kind = 'compile'` with no join.
- A boolean is an `INTEGER` that is 0 or 1.
- A time is integer milliseconds since the Unix epoch. A column with a unit
  carries it in its name: `_ms`, `_us`, `_kib`, `_mib`, `_bytes`.
- A whole number is a `BIGINT`, because a time in milliseconds or a size in
  bytes can need more than 32 bits on some engines. An id and a reference to
  one stay `INTEGER`. A `BIGINT` or `REAL` column has a `CHECK` that the
  value equals its `CAST` to the type, because the column itself accepts
  text, a blob or a fraction.
- A path is a row of `paths`: a root (`source`, `build` or `external`) and
  a path under it. A `source` or `build` path is relative, with `/` between
  parts and `.` for the root itself. An `external` path is absolute and
  resolved through symlinks on the machine of the build. To make a path
  absolute again, join it to the spelling of its root at position 0 in
  `root_spellings`.
- `NULL` means that the value is not known or does not apply.

## Tables

### meta

One row, `id = 1`:

| Column | Meaning |
|---|---|
| `schema_version` | The version of the schema, 1. `longpole query` refuses a report of another version. |
| `longpole_version` | The longpole that wrote the report. |
| `created_ms` | When the report was written. |
| `build` | The operation name of the build, such as `2026-12-20_19-46-45.103`. `NULL` when the store had no build. |
| `key` | The configure key the build lies under. `NULL` exactly when `build` is. |
| `cmake_version` | The CMake that configured the build tree. `NULL` when unknown. |
| `generator` | The CMake generator, such as `Ninja`. `NULL` when unknown. |

A store without a build still gets a report. Its `build` is `NULL`, and a
`store` warning says why.

### Lookups

Each lookup has the columns `id`, `name` and `description`, and lists every
value of one enumeration. These are the values of schema version 1:

| Lookup | Values | Used by |
|---|---|---|
| `session_kinds` | configure, build, test, install | `sessions.kind` |
| `roles` | configure, generate, compile, link, custom, build, cmakeBuild, cmakeInstall, install, ctest, test | `commands.role` |
| `action_kinds` | compile, link, custom, test, install | `actions.kind` |
| `outcomes` | executed, cache_hit, failed | `actions.outcome` |
| `placements` | local, remote | `actions.placement` |
| `phase_names` | queued, running, transferring | `action_phases.phase` |
| `node_types` | action, file, target, resource | `nodes.type`, `edge_ends` |
| `edge_types` | belongs_to, writes, reads, artifact_of, defined_in, waited_for, uses | `edges.type`, `edge_ends` |
| `read_kinds` | explicit, discovered, order_only, tool | `edge_reads.kind` |
| `wait_causes` | data, order, session, resource | `edge_waits.cause` |
| `origins` | measured, matched, modeled | `edges.origin` |
| `roots` | source, build, external | `paths.root`, `root_spellings.root` |
| `target_types` | EXECUTABLE, STATIC_LIBRARY, SHARED_LIBRARY, MODULE_LIBRARY, OBJECT_LIBRARY, INTERFACE_LIBRARY, UTILITY, UNKNOWN_LIBRARY | `target_facts.type` |
| `target_edge_kinds` | links, orders, compiles_with, depends | `target_edges.kind` |
| `fact_types` | command, target, target_edge, test, session | `edge_facts.fact_type` |
| `warning_sources` | capture, store, graph, schedule, plugin | `warnings.source` |
| `plugin_statuses` | ok, failed | `plugins.status` |

A newer CMake can write a snippet role or a target type that this longpole
does not know. The report keeps it: the writer adds the value to `roles` or
`target_types` with the description "not known to this longpole", and a
`store` warning names it.

`edge_ends` lists the node types each edge type may join:

| Edge type | From | To |
|---|---|---|
| `belongs_to` | action | target |
| `writes` | action | file |
| `reads` | file | action |
| `artifact_of` | file | target |
| `defined_in` | action | file |
| `defined_in` | target | file |
| `waited_for` | action | action |
| `uses` | action | resource |

[graph.md](graph.md) says what each node and edge means and which step of
longpole makes it.

### Facts

The facts hold what CMake recorded and nothing derived from it.

| Table | One row is |
|---|---|
| `root_spellings` | One way the source root or the build directory was written. Position 0 is the path with symlinks resolved; the others are as CMake wrote them. |
| `paths` | One path the report names, unique by root and path. |
| `hosts` | One machine, from the `staticSystemInformation` of an index. `logical_cpus` is the number of cores the build could use at once. |
| `sessions` | One stored operation, at most one of each kind. `start_ms` and `duration_ms` span its commands. |
| `session_labels` | One label the operation was stored with, such as `sha:<commit>`. |
| `commands` | One command CMake launched and timed, from one instrumentation snippet. Its `key` is `<session kind>:<n>`, with n counting the commands of the session in start order. Its `command_line` is the line as CMake wrote it, and `stdout` and `stderr` hold what it printed when CMake kept it. Its `action_id` names its action, and is `NULL` for a wrapper such as `cmakeBuild`. |
| `command_args` | One word of the command line. The split is a guess for display, because CMake does not quote the line. |
| `command_outputs` | One file a command wrote, with its size when the command ended. |
| `command_metrics` | The resource usage of a command's child processes: peak memory and CPU time. |
| `command_host_load` | The memory and load average of the whole machine before and after a command. |
| `command_extra` | One snippet field this longpole has no column for, such as one of a newer CMake, as JSON. |
| `backtraces` | One CMake call stack. |
| `frames` | One call of a backtrace. Position 0 is the innermost call, such as `add_library`. |
| `target_facts` | One target of the File API reply, built here or imported. `fileapi_id` is unique; `name` is not. |
| `target_labels` | One value of the `LABELS` property of a target. |
| `target_sources` | One source file of a target, in the order of the File API reply. |
| `target_artifacts` | One file a target produces, such as its library or program. |
| `target_edges` | One dependency of a target on another target, or on a link item that is no target, such as `-lm`. |
| `tests` | One test of the listing of `ctest --show-only=json-v1`. A name is not unique: tests of one name can come from two directories. |
| `test_args` | One word of the command of a test. A test without a command has no rows. |
| `test_properties` | One property of a test, such as `TIMEOUT`, with its value as JSON. |

### The graph

| Table | One row is |
|---|---|
| `nodes` | One node of any type: its `type`, its stable `key`, a `note` for a person and the plugin that made it (`plugin_id`, `NULL` for the core). |
| `actions` | An action node: something the build did, made of the commands whose `action_id` is this node. Its span runs from the earliest start to the latest end of those commands. `test_id` and `passed` are set only for a test. |
| `action_phases` | The time an action spent in one phase, as remote execution reports it. |
| `files` | A file node, with its path and whether the build produces it. |
| `targets` | A target node, with its facts in `target_facts`. |
| `resources` | A resource node: a capacity an action holds while it runs, such as a job pool. Nothing in longpole makes one yet. |
| `edges` | One edge. There is at most one per type, source and target. Its `origin` says how it is known, its `reason_text` says why in one sentence, and its `reason_backtrace_id` points at the CMake call behind it, when there is one. |
| `edge_reads` | How the action read the file, for a `reads` edge. |
| `edge_waits` | Why the action waited, for a `waited_for` edge. |
| `edge_facts` | One fact that makes an edge true, in the column that its `fact_type` names. |
| `ext` | The data one plugin keeps on one node or one edge, a JSON object in the plugin's own shape. |

These are the forms of node keys:

```text
compile:<target>:<root>:<source path>
link:<target>
custom:<root>:<output>,...
custom:#<command key>
test:<name>
install
target:<File API id>
file:<root>:<path>
resource:<name>
```

`<target>` is the File API id of the target, or its name when no single
target has that name. The same action key in a later session gets
`@<session kind>` after it.

### Plugins and warnings

| Table | One row is |
|---|---|
| `plugins` | One plugin chosen for the report: its version, its status, the time it took and, when it failed, why. |
| `warnings` | Something longpole noticed while it wrote the report: wrong, but not fatal. `source` says which part raised it. A `capture` warning names its session, and a `plugin` warning names its plugin. Ids follow the order the warnings were raised in. |

`report` writes the row of a plugin before the plugin runs, because the
nodes and edges the plugin makes refer to it as their author. Until the
plugin ends, the row says `failed` with the message "did not finish". Then
the row gets its real status. Of a plugin that fails, the report keeps this
row and nothing else. A reader never sees the placeholder, because the
report is written under a temporary name and renamed into place only when
it is complete.

## Principles

Nine principles shape the schema. The schema itself enforces each one where
SQL can, and the writers of the report hold the rest.

1. Facts stay apart from the graph. The facts are sessions, commands,
   targets and their dependencies from the File API, and the test listing.
   The graph is actions, files, targets and edges. The graph refers to the
   facts with foreign keys and copies nothing from them. The commands of an
   action are the rows of `commands` whose `action_id` is that action. The
   source, outputs, language and configuration of an action come from its
   commands, the size of a file from `command_outputs` and the artifacts of a
   target from `target_artifacts`. The labels of a build are the rows of
   `session_labels`. No table has a column for these copies, so a writer
   cannot fill one.
2. Every row has an integer surrogate key. A stable text key, such as
   `compile:<target>:source:a.c`, is a separate unique `key` column. Two
   reports of one build give the same thing the same key, so a client can
   compare them. A test of longpole checks that every table has a one-column
   `INTEGER` primary key, and `UNIQUE` holds the keys.
3. No lists and no JSON inside a column. Each list is a table with a
   position: the words of a command line, labels, phases, the frames of a
   backtrace and the facts of an edge. A `UNIQUE` constraint on the owner and the
   position keeps the order unambiguous. Three columns hold JSON on purpose.
   `ext.data` holds what a plugin keeps, in its own shape. The writer
   serializes it from an object. A `CHECK` refuses text that is not wrapped
   in braces. `command_extra.value_json` and `test_properties.value_json`
   hold CMake values of any shape that no step of longpole reads. SQLite reads all three with `json_extract`.
4. Every enumeration is a lookup table with a description. A foreign key
   refuses a value the lookup does not list, and a client reads the
   vocabulary of the model from the report. A column refers to the `name` of
   the lookup, so a query or a `CHECK` compares with the text.
5. Nodes are a supertype with subtypes. `nodes` has the columns all
   nodes share. The attributes of each type are in `actions`, `files`,
   `targets` or `resources`, so no table has a column that only some types
   use. Each subtype table has a `node_type` column fixed by a `CHECK`, such
   as `node_type = 'action'`, and a foreign key `(node_id, node_type)` to
   `nodes (id, type)`. With these, plain standard SQL refuses an `actions`
   row on a file node.
6. All edges are in one table. One recursive query walks the whole graph
   through `edges`. The attributes of one edge type are in a side table:
   the read kind in `edge_reads` and the wait cause in `edge_waits`. Each
   side table has a fixed `edge_type` column and a foreign key to
   `edges (id, type)`, the same pattern as the node subtypes. An edge copies
   the types of its two nodes. A foreign key from
   `(type, source_type, target_type)` to `edge_ends` then refuses an edge
   between the wrong types of node. The constraint
   `UNIQUE (type, source_id, target_id)` allows one edge of a type between two nodes, and a `CHECK` refuses an
   edge from a node to itself.
7. Each path is one row of `paths`. File nodes, working directories,
   sources, artifacts, test programs and the CMake files of backtraces refer
   to it. The constraint `UNIQUE (root, path)` keeps one row per path, and a `CHECK` makes
   an `external` path absolute and every other path relative.
8. Times are integer milliseconds. A time is milliseconds since the
   epoch and a duration is milliseconds, and every unit is in the column
   name. The `CAST` checks of the conventions refuse a fraction or text in
   a whole-number column, and other checks refuse a negative duration or
   size.
9. The schema enforces what it can. Foreign keys, `CHECK` and `UNIQUE`
   constraints and the `edge_ends` table hold the rules above. A write that
   breaks one of them fails and leaves no wrong row. SQLite checks foreign
   keys only when a connection asks, and every connection longpole opens
   asks.

Some constraints hold one rule each:

- `meta` has one row, and `build` and `key` are both set or both `NULL`.
- An action has `test_id` and `passed` only when its kind is `test`.
- A `waited_for` edge has the origin `modeled` and no plugin as its author:
  only the schedule of longpole makes one.
- An `edge_facts` row sets exactly the one reference column that its
  `fact_type` names.
- An `ext` row is on a node or on an edge, never both, and a plugin has at
  most one entry on each.
- A plugin has a message exactly when its status is `failed`.
- A warning names a plugin exactly when its source is `plugin`, and a
  `capture` warning names a session.

### Rules the writers keep

A few rules need a row to exist in another table, which no portable
constraint can say. The core, the schedule and the methods a plugin writes through keep them,
and a test of longpole checks them on a built report:

- Every node has exactly one subtype row.
- Every `reads` edge has an `edge_reads` row, and every `waited_for` edge an
  `edge_waits` row.
- Every edge has at least one fact.
- Every action has at least one command.

## Example queries

The examples ran on the report of a small project. Its library `util`
compiles `util.cpp`, its program `app` compiles `main.cpp` and links `util`,
both sources include `include/common.hpp`, and the test `app_runs` runs
`app`. The build used Clang with `-ftime-trace -ftime-trace-granularity=0`,
and the report ran with `--plugins clang`. The directory
[`tests/e2e/queries`](../tests/e2e/queries) has more queries, and the
expected files of the test projects hold their answers.

### Who reads a file

```sql
SELECT reader.key AS reader, r.kind AS read_kind, e.origin
FROM paths p
JOIN files f ON f.path_id = p.id
JOIN edges e ON e.source_id = f.node_id AND e.type = 'reads'
JOIN edge_reads r ON r.edge_id = e.id
JOIN nodes reader ON reader.id = e.target_id
WHERE p.root = 'source' AND p.path = 'include/common.hpp'
ORDER BY reader.key;
```

```text
reader                                               read_kind   origin
compile:app::@6890427a1f51a3e7e1df:source:main.cpp   discovered  measured
compile:util::@6890427a1f51a3e7e1df:source:util.cpp  discovered  measured
```

The clang plugin found these reads in the compile traces. Without it, the
report knows of no action that reads the header.

### The slowest actions of a target

```sql
SELECT n.key, a.kind, a.outcome,
       MAX(c.start_ms + c.duration_ms) - MIN(c.start_ms) AS span_ms
FROM target_facts tf
JOIN targets t ON t.target_fact_id = tf.id
JOIN edges e ON e.target_id = t.node_id AND e.type = 'belongs_to'
JOIN actions a ON a.node_id = e.source_id
JOIN nodes n ON n.id = a.node_id
JOIN commands c ON c.action_id = a.node_id
WHERE tf.name = 'app'
GROUP BY a.node_id, n.key, a.kind, a.outcome
ORDER BY span_ms DESC
LIMIT 10;
```

```text
key                                                 kind     outcome   span_ms
link:app::@6890427a1f51a3e7e1df                     link     executed  48
compile:app::@6890427a1f51a3e7e1df:source:main.cpp  compile  executed  27
test:app_runs                                       test     executed  2
```

An action has no time of its own: its span comes from its commands.

### What each action waited for

```sql
SELECT waiter.key AS waiter, waited.key AS waited_for, w.cause, e.reason_text
FROM edges e
JOIN edge_waits w ON w.edge_id = e.id
JOIN nodes waiter ON waiter.id = e.source_id
JOIN nodes waited ON waited.id = e.target_id
ORDER BY waiter.key, waited.key;
```

```text
waiter                            waited_for                                           cause  reason_text
link:app::@6890427a1f51a3e7e1df   compile:app::@6890427a1f51a3e7e1df:source:main.cpp   data   link app reads CMakeFiles/app.dir/main.cpp.o, written by compile main.cpp
link:app::@6890427a1f51a3e7e1df   link:util::@6890427a1f51a3e7e1df                     order  app links util (CMakeLists.txt:7 target_link_libraries)
link:util::@6890427a1f51a3e7e1df  compile:util::@6890427a1f51a3e7e1df:source:util.cpp  data   link libutil.a reads CMakeFiles/util.dir/util.cpp.o, written by compile util.cpp
test:app_runs                     link:app::@6890427a1f51a3e7e1df                      data   test app_runs reads app, written by link app
```

`edge_facts` holds the facts behind each wait.

### The critical path

This query is
[`tests/e2e/queries/critical_path.sql`](../tests/e2e/queries/critical_path.sql).
For each session it walks every chain of `waited_for` edges and keeps the
chain whose actions add up to the longest time. It walks every chain, which
is fine for a small build.

```sql
WITH RECURSIVE
span (action, session, ms, label) AS (
  SELECT a.node_id, a.session_id, MAX(c.start_ms + c.duration_ms) - MIN(c.start_ms), n.key
  FROM actions a
  JOIN nodes n ON n.id = a.node_id
  JOIN commands c ON c.action_id = a.node_id
  GROUP BY a.node_id, a.session_id, n.key),
wait (waiter, waited) AS (
  -- A wait on an action of an earlier session starts no chain of this one.
  SELECT e.source_id, e.target_id
  FROM edges e
  JOIN span w ON w.action = e.source_id
  JOIN span d ON d.action = e.target_id
  WHERE e.type = 'waited_for' AND w.session = d.session),
chain (session, last, total_ms, labels) AS (
  SELECT session, action, ms, label FROM span
  WHERE action NOT IN (SELECT waiter FROM wait)
  UNION ALL
  SELECT chain.session, wait.waiter, chain.total_ms + span.ms,
         chain.labels || ' -> ' || span.label
  FROM chain
  JOIN wait ON wait.waited = chain.last
  JOIN span ON span.action = wait.waiter),
ranked AS (
  SELECT session, total_ms, labels,
         ROW_NUMBER() OVER (PARTITION BY session ORDER BY total_ms DESC, labels DESC) AS r
  FROM chain)
SELECT s.kind AS session, ranked.labels AS chain
FROM ranked
JOIN sessions s ON s.id = ranked.session
WHERE ranked.r = 1 AND ranked.total_ms > 0
ORDER BY s.id;
```

```text
session  chain
build    compile:util::@6890427a1f51a3e7e1df:source:util.cpp -> link:util::@6890427a1f51a3e7e1df -> link:app::@6890427a1f51a3e7e1df
test     test:app_runs
```

The query only reads, and `longpole query` opens the report read-only. The
file starts with a comment, so pass it after `--`:

```console
$ longpole query report.db -- "$(cat tests/e2e/queries/critical_path.sql)"
```

### What a plugin measured

```sql
SELECT n.key,
       json_extract(x.data, '$.headers') AS headers,
       json_extract(x.data, '$.compiler_us') AS compiler_us
FROM ext x
JOIN plugins p ON p.id = x.plugin_id
JOIN nodes n ON n.id = x.node_id
WHERE p.name = 'clang'
ORDER BY n.key;
```

```text
key                                                  headers  compiler_us
compile:app::@6890427a1f51a3e7e1df:source:main.cpp   1        3043
compile:util::@6890427a1f51a3e7e1df:source:util.cpp  1        2937
```

[plugins/clang.md](plugins/clang.md) describes what the clang plugin keeps in
`ext`.

## Analysis belongs to the client

The report holds the graph and the facts, and no analysis. It has no table
of the critical path, of the use of the cores or of any other total. A
client, such as a script or a viewer, computes what it needs with queries
like those above. So the schema aims to let a client ask as much as
possible.

The `waited_for` edges stay in the report because a client cannot derive
them from the raw commands. They say why an action waited.

Advice for a person, such as a hint on what to fix, is no part of the
report. A program that shows the report adds it.

Two things are planned on top of the database. When it is clear what
clients ask, longpole will add views or similar ready queries for the usual
analyses. An export will write one HTML file with the database inside. It
will show the graph in a browser through sql.js, with tabs for the analyses
and filters such as "only the critical path". A browser cannot draw a
million edges, so it will show the graph of targets or a filtered part. The
export is for videos and talks; daily work uses queries.
