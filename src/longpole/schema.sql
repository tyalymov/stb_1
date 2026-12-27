-- The schema of report.db, the report of one build that `longpole report` writes.
--
-- Tables and how they refer to each other ("A --> B" means a column of A holds a
-- key of B):
--
--   meta                     one row: the schema version and the build of the report
--
--   edge_ends                which node types an edge type may join
--     edge_type   --> edge_types.name
--     source_type --> node_types.name
--     target_type --> node_types.name
--
--   The facts of the build, as CMake recorded them:
--
--   root_spellings           every spelling of the source and build roots
--   paths                    every path, once, as a root and a path under it
--   hosts                    the machines the sessions ran on
--   sessions                 one per stored operation: configure, build, test, install
--     host_id --> hosts
--     session_labels           the labels the operation was stored with
--   commands                 one per instrumentation snippet
--     session_id --> sessions, action_id --> actions
--     working_dir_path_id, source_path_id --> paths
--     command_args             the command line split into words, for display
--     command_outputs          the files it wrote, with their sizes (path_id --> paths)
--     command_metrics          its resource usage
--     command_host_load        the memory and load of the machine around it
--     command_extra            snippet fields this longpole does not know
--   backtraces               a CMake call stack
--     frames                   its calls, innermost first (path_id --> paths)
--   target_facts             one per target of the File API reply
--     defined_at_backtrace_id --> backtraces
--     target_labels            its labels
--     target_sources, target_artifacts   its files (path_id --> paths)
--   target_edges             a dependency between targets
--     target_fact_id, dependency_fact_id --> target_facts
--     backtrace_id --> backtraces
--   tests                    one per test of the test listing
--     program_path_id, working_dir_path_id --> paths
--     defined_at_backtrace_id --> backtraces
--     test_args, test_properties
--
--   The execution graph over the facts. It copies no fact and refers to them instead:
--
--   plugins                  one per plugin chosen for the report, with how it ended
--   nodes                    every node: its type, a stable key, a note and its author
--     plugin_id --> plugins (NULL: the core)
--     actions                  an action node    (node_id, node_type) --> nodes (id, type)
--       session_id --> sessions, test_id --> tests
--       action_phases            time it spent in each phase
--     files                    a file node       path_id --> paths
--     targets                  a target node     target_fact_id --> target_facts
--     resources                a resource node
--   edges                    every edge, so one recursive query walks the graph
--     (source_id, source_type), (target_id, target_type) --> nodes (id, type)
--     (type, source_type, target_type) --> edge_ends
--     reason_backtrace_id --> backtraces, plugin_id --> plugins
--     edge_reads               how the action read the file, for a reads edge
--     edge_waits               why the action waited, for a waited_for edge
--     edge_facts               the facts that make the edge true, each pointing at one row
--                              of commands, target_facts, target_edges, tests or sessions
--   ext                      data of a plugin on one node or edge, a JSON object
--     node_id --> nodes, edge_id --> edges, plugin_id --> plugins
--   warnings                 what longpole noticed while it wrote the report
--     session_id --> sessions, plugin_id --> plugins
--
--   A table indented under another holds one of its lists, optional parts or subtypes and
--   refers to it by <table>_id or node_id. A TEXT column with REFERENCES <lookup> (name)
--   holds a name from that lookup.
--
--   lookups                  the vocabulary of the model, one table per enumeration:
--     session_kinds  roles        action_kinds  outcomes     placements  phase_names
--     node_types     edge_types   read_kinds    wait_causes  origins     roots
--     target_types   target_edge_kinds          fact_types   warning_sources
--     plugin_statuses
--
-- Every lookup has the columns (id, name, description). Other tables refer to a lookup by its
-- name, so a query reads kind = 'compile' without a join, and the foreign key refuses a value
-- the lookup does not list. Read the descriptions to learn the model:
--
--   SELECT name, description FROM edge_types;
--
-- Every row has an integer surrogate key. Most tables have an id column of their own. A table
-- that adds one row to a row of another (command_metrics, command_host_load, the node
-- subtypes, edge_reads and edge_waits) takes the id of that row as its primary key, so the
-- two rows share one surrogate key.
--
-- Times are integer milliseconds since the Unix epoch, and each column with a unit carries it
-- in its name (_ms, _us, _kib, _mib, _bytes). A whole number is a BIGINT, since a time in
-- milliseconds or a size in bytes outgrows the 32 bits an INTEGER has on some engines; an id
-- and a reference to one stay INTEGER. A BIGINT or REAL column has a CHECK that its value
-- equals its CAST to the type, because a column refuses no text, blob or fraction by itself.
-- A list is a table with a position column that counts from 0. A boolean is an INTEGER that
-- is 0 or 1. The comments inside each CREATE TABLE stay in sqlite_master, so the database
-- describes itself.
--
-- Each table comes after every table it refers to.

CREATE TABLE meta (
    -- The report itself: always exactly one row.
    id INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version BIGINT NOT NULL CHECK (schema_version = CAST(schema_version AS BIGINT) AND schema_version >= 1), -- version of this schema; a reader refuses another
    longpole_version TEXT NOT NULL, -- the longpole that wrote the report
    created_ms BIGINT NOT NULL CHECK (created_ms = CAST(created_ms AS BIGINT) AND created_ms >= 0), -- when the report was written
    build TEXT, -- operation name of the build, such as 2026-12-20_19-46-45.103; NULL when the store had no build
    key TEXT, -- configure key the build lies under; NULL without a build
    cmake_version TEXT, -- version of the CMake that configured the build tree; NULL when unknown
    generator TEXT, -- CMake generator of the build tree, such as Ninja; NULL when unknown
    CHECK ((build IS NULL) = (key IS NULL))
);

CREATE TABLE session_kinds (
    -- Lookup: the stages of a pass over a build tree; one session per stored operation.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE roles (
    -- Lookup: what a command was, as the role field of its instrumentation snippet says.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE action_kinds (
    -- Lookup: what an action node was; the commands of one action share its key.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE outcomes (
    -- Lookup: how an action ended.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE placements (
    -- Lookup: where an action ran.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE phase_names (
    -- Lookup: the phases an action can report time for; each at most once per action.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE node_types (
    -- Lookup: the node types of the execution graph; there are no others.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE edge_types (
    -- Lookup: the edge types of the execution graph; edge_ends says which node types each joins.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE read_kinds (
    -- Lookup: how an action read a file, on a reads edge.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE wait_causes (
    -- Lookup: why an action waited for another, on a waited_for edge.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE origins (
    -- Lookup: how an edge is known.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE roots (
    -- Lookup: what a stored path is relative to.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE target_types (
    -- Lookup: the type of a CMake target, as the File API spells it.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE target_edge_kinds (
    -- Lookup: the kinds of dependency between two targets in the File API reply.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE fact_types (
    -- Lookup: the kinds of fact the reason of an edge can point at; each names the table of the fact.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE warning_sources (
    -- Lookup: which part of longpole raised a warning.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE plugin_statuses (
    -- Lookup: how the run of a plugin ended.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL CHECK (description <> '')
);

CREATE TABLE edge_ends (
    -- The node types each edge type may join. Every edge refers to one row here, so an edge
    -- between other node types is refused.
    id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL REFERENCES edge_types (name),
    source_type TEXT NOT NULL REFERENCES node_types (name), -- type of the node the edge leaves
    target_type TEXT NOT NULL REFERENCES node_types (name), -- type of the node the edge enters
    UNIQUE (edge_type, source_type, target_type)
);

INSERT INTO session_kinds (name, description) VALUES
    ('configure', 'The cmake run that configured and generated the build tree. Its File API reply gives the targets and their dependencies.'),
    ('build', 'One build of the tree, by cmake --build or by the build tool itself. Its commands are the compiles, links and custom commands.'),
    ('test', 'One ctest run that ran tests. Each test is a command of it.'),
    ('install', 'One cmake --install run.');

INSERT INTO roles (name, description) VALUES
    ('configure', 'CMake configuring the project. It encloses the configure session and makes no action.'),
    ('generate', 'CMake writing the build system after the configure. It makes no action.'),
    ('compile', 'A compiler run on one source of a target.'),
    ('link', 'A step of the link of a target: the linker or archiver, or the rm, ranlib or touch around it.'),
    ('custom', 'A command of add_custom_command or add_custom_target, build events (PRE_BUILD, PRE_LINK, POST_BUILD) included.'),
    ('build', 'A run of the build tool, such as ninja or make, that encloses the commands of a build. It has no command line and makes no action.'),
    ('cmakeBuild', 'A cmake --build run that encloses the commands of a build. It makes no action.'),
    ('cmakeInstall', 'A cmake --install run that encloses the install scripts. When its session recorded no install command, it is the install action.'),
    ('install', 'One install script that cmake --install ran.'),
    ('ctest', 'A ctest run that encloses the tests. It makes no action.'),
    ('test', 'One test that ctest ran.');

INSERT INTO action_kinds (name, description) VALUES
    ('compile', 'The compile of one source of one target: the commands of a session with that target and source.'),
    ('link', 'The link of one target: the link command and the archive steps around it.'),
    ('custom', 'A custom command, keyed by the files it produces. One without outputs is one action per command.'),
    ('test', 'One test, keyed by its name.'),
    ('install', 'The install of the build tree, one per session that installed.');

INSERT INTO outcomes (name, description) VALUES
    ('executed', 'The action ran. The core gives it to every action whose last command did not exit non-zero.'),
    ('cache_hit', 'A cache gave the outputs and the tool did not run. Only a plugin sets it.'),
    ('failed', 'The last command of the action exited non-zero.');

INSERT INTO placements (name, description) VALUES
    ('local', 'The action ran on the machine of the build. This is the default.'),
    ('remote', 'The action ran on a remote executor. Only a plugin sets it.');

INSERT INTO phase_names (name, description) VALUES
    ('queued', 'Time the action waited for an executor before it ran.'),
    ('running', 'Time the action ran.'),
    ('transferring', 'Time spent moving the inputs or outputs of the action to or from a remote executor.');

INSERT INTO node_types (name, description) VALUES
    ('action', 'Something the build did: one or more commands that belong together, such as the compile of one source.'),
    ('file', 'A file the build read or wrote.'),
    ('target', 'A CMake target, built here or not.'),
    ('resource', 'A shared capacity an action must hold while it runs, such as a job pool or a remote executor. Nothing in longpole makes one yet.');

INSERT INTO edge_types (name, description) VALUES
    ('belongs_to', 'From an action to a target: the action builds or tests the target.'),
    ('writes', 'From an action to a file: the action produced the file.'),
    ('reads', 'From a file to an action: the action consumed the file. The read kind says how.'),
    ('artifact_of', 'From a file to a target: the file is an artifact of the target.'),
    ('defined_in', 'From an action or a target to a file: the CMakeLists.txt that holds the add_test call of a test, or that defines the target.'),
    ('waited_for', 'From an action to an action: the source could not start before the target ended. Only the schedule of the core makes it, and the wait cause says why. A longest path over these edges is a lower bound of the build time.'),
    ('uses', 'From an action to a resource: the action held the resource while it ran.');

INSERT INTO read_kinds (name, description) VALUES
    ('explicit', 'An input the build declares, such as the source of a compile, the objects of a link or the program of a test.'),
    ('discovered', 'An input the tool found as it ran, such as a header of a compile.'),
    ('order_only', 'A file the build only orders before the action.'),
    ('tool', 'A program the action ran to do its work, such as a code generator.');

INSERT INTO wait_causes (name, description) VALUES
    ('data', 'The waiter read a file the other action wrote.'),
    ('order', 'The build tool ordered the waiter after the other action, as the target dependencies say.'),
    ('session', 'The session ran the two one after another, as ctest without -j does.'),
    ('resource', 'Both needed a resource the build had too little of. Nothing sets it yet.');

INSERT INTO origins (name, description) VALUES
    ('measured', 'Read off a command, such as an output a command wrote.'),
    ('matched', 'Joined from facts of CMake, such as a test whose program is an artifact of a target.'),
    ('modeled', 'Derived by a rule about how the build tool schedules work.');

INSERT INTO roots (name, description) VALUES
    ('source', 'Relative to the top source directory of the project, with / between parts, and . for the directory itself.'),
    ('build', 'Relative to the build directory, written like a source path. A build directory inside the source tree is still build.'),
    ('external', 'In neither tree, such as a system header. The path is absolute and resolved through symlinks on the machine of the build.');

INSERT INTO target_types (name, description) VALUES
    ('EXECUTABLE', 'A program, from add_executable.'),
    ('STATIC_LIBRARY', 'An archive of objects, linked into its consumers.'),
    ('SHARED_LIBRARY', 'A shared library, loaded by its consumers when they start.'),
    ('MODULE_LIBRARY', 'A plugin library, loaded at run time and never linked against.'),
    ('OBJECT_LIBRARY', 'Objects compiled once for other targets, with no archive of their own.'),
    ('INTERFACE_LIBRARY', 'A library built nowhere. It only passes usage requirements and dependencies to its consumers.'),
    ('UTILITY', 'A target of add_custom_target. It runs commands and has no compile or link.'),
    ('UNKNOWN_LIBRARY', 'An imported library whose kind CMake was not told, from add_library(... UNKNOWN IMPORTED).');

INSERT INTO target_edge_kinds (name, description) VALUES
    ('links', 'From target_link_libraries. On an interface or imported target it is the interface: what a consumer inherits.'),
    ('orders', 'From add_dependencies.'),
    ('compiles_with', 'A dependency the compile needs. On an interface or imported target it is the interface: what a consumer inherits.'),
    ('depends', 'What the generator makes the target wait for (dependencies in the File API), with interface libraries looked through. It decides the build order; the other kinds explain it.');

INSERT INTO fact_types (name, description) VALUES
    ('command', 'A command CMake timed, a row of commands.'),
    ('target', 'A target from the File API reply, a row of target_facts.'),
    ('target_edge', 'A dependency between targets from the File API reply, a row of target_edges.'),
    ('test', 'A test from the test listing, a row of tests.'),
    ('session', 'A whole session, a row of sessions, for a wait that comes from the order of a session.');

INSERT INTO warning_sources (name, description) VALUES
    ('capture', 'The callback, while it stored an operation: a file it could not copy or tests it could not list. The warning names the session.'),
    ('store', 'Reading the store into the report: a missing configure, a reply or listing that cannot be read, a trace file that is not there.'),
    ('graph', 'A step of the core that builds the graph: an ambiguous target name, a file two actions write, a test missing from the listing.'),
    ('schedule', 'The schedule of the core: waits that the measured times rule out, or cycles it broke.'),
    ('plugin', 'A plugin, for something it could not do while the rest of its work stands. The warning names the plugin.');

INSERT INTO plugin_statuses (name, description) VALUES
    ('ok', 'The plugin finished, and what it wrote is in the report.'),
    ('failed', 'The plugin raised an error or did what it may not. Nothing it wrote is in the report, and the message says why.');

INSERT INTO edge_ends (edge_type, source_type, target_type) VALUES
    ('belongs_to', 'action', 'target'),
    ('writes', 'action', 'file'),
    ('reads', 'file', 'action'),
    ('artifact_of', 'file', 'target'),
    ('defined_in', 'action', 'file'),
    ('defined_in', 'target', 'file'),
    ('waited_for', 'action', 'action'),
    ('uses', 'action', 'resource');

-- The facts of the build. They hold what CMake recorded and nothing derived from it. The
-- commands follow the nodes of the graph below, because each names its action.

CREATE TABLE root_spellings (
    -- Each way the source root and the build directory were written: resolved through symlinks
    -- and as CMake wrote them. A client joins a path to a root with the spelling at position 0.
    id INTEGER PRIMARY KEY,
    root TEXT NOT NULL REFERENCES roots (name) CHECK (root <> 'external'),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0), -- 0 is the path with symlinks resolved
    spelling TEXT NOT NULL CHECK (spelling LIKE '/%'), -- an absolute path on the machine of the build
    UNIQUE (root, position),
    UNIQUE (root, spelling)
);

CREATE TABLE paths (
    -- Every path the report names, once. Files, working directories and the CMake files of
    -- backtraces refer to a row here.
    id INTEGER PRIMARY KEY,
    root TEXT NOT NULL REFERENCES roots (name),
    path TEXT NOT NULL, -- relative to the root with / between parts and . for the root itself; absolute when external
    UNIQUE (root, path),
    CHECK ((root = 'external') = (path LIKE '/%'))
);

CREATE TABLE hosts (
    -- A machine, as the staticSystemInformation of an index describes it. Any field is NULL
    -- when the platform does not report it; a core count is NULL too when CMake gave 0 or less.
    id INTEGER PRIMARY KEY,
    os_name TEXT, -- such as Linux or macOS
    os_version TEXT,
    hostname TEXT,
    processor_name TEXT,
    logical_cpus BIGINT CHECK (logical_cpus = CAST(logical_cpus AS BIGINT) AND logical_cpus > 0), -- the number of cores the build could use at once
    physical_cpus BIGINT CHECK (physical_cpus = CAST(physical_cpus AS BIGINT) AND physical_cpus > 0),
    total_memory_mib BIGINT CHECK (total_memory_mib = CAST(total_memory_mib AS BIGINT) AND total_memory_mib >= 0)
);

CREATE TABLE sessions (
    -- One stored operation of the pass, at most one of each kind.
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL UNIQUE REFERENCES session_kinds (name),
    operation TEXT NOT NULL UNIQUE, -- id of the operation in the store: <key>/<kind>/<name>
    start_ms BIGINT NOT NULL CHECK (start_ms = CAST(start_ms AS BIGINT) AND start_ms >= 0), -- earliest start among its commands
    duration_ms BIGINT NOT NULL CHECK (duration_ms = CAST(duration_ms AS BIGINT) AND duration_ms >= 0), -- from that start to the latest end among its commands
    host_id INTEGER REFERENCES hosts (id) -- NULL when the index did not describe the machine
);

CREATE TABLE session_labels (
    -- The labels the operation was stored with, such as sha:<commit>.
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    label TEXT NOT NULL,
    UNIQUE (session_id, position)
);

CREATE TABLE backtraces (
    -- A CMake call stack: where a target, a target dependency or a test was declared.
    id INTEGER PRIMARY KEY
);

CREATE TABLE frames (
    -- One call of a backtrace. Position 0 is the innermost call, such as add_library itself.
    id INTEGER PRIMARY KEY,
    backtrace_id INTEGER NOT NULL REFERENCES backtraces (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    path_id INTEGER NOT NULL REFERENCES paths (id), -- the CMakeLists.txt or .cmake file
    line BIGINT CHECK (line = CAST(line AS BIGINT) AND line >= 1), -- NULL when CMake gave none
    command TEXT, -- the CMake command called there; NULL when CMake gave none
    UNIQUE (backtrace_id, position)
);

CREATE TABLE target_facts (
    -- One target of the File API reply, built here or not.
    id INTEGER PRIMARY KEY,
    fileapi_id TEXT NOT NULL UNIQUE, -- the File API id, unique in the build tree
    name TEXT NOT NULL, -- as written in CMakeLists.txt; several targets can share it
    type TEXT NOT NULL REFERENCES target_types (name),
    imported INTEGER NOT NULL CHECK (imported IN (0, 1)), -- 1 for an IMPORTED target, built elsewhere
    defined_at_backtrace_id INTEGER REFERENCES backtraces (id) -- the add_library or add_executable call
);

CREATE TABLE target_labels (
    -- The LABELS property of a target.
    id INTEGER PRIMARY KEY,
    target_fact_id INTEGER NOT NULL REFERENCES target_facts (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    label TEXT NOT NULL,
    UNIQUE (target_fact_id, position)
);

CREATE TABLE target_sources (
    -- The source files of a target, in the order of the File API reply.
    id INTEGER PRIMARY KEY,
    target_fact_id INTEGER NOT NULL REFERENCES target_facts (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    path_id INTEGER NOT NULL REFERENCES paths (id),
    generated INTEGER NOT NULL CHECK (generated IN (0, 1)), -- 1 when the build generates the file
    language TEXT, -- in the File API spelling, such as CXX; NULL for a source that is not compiled
    UNIQUE (target_fact_id, position)
);

CREATE TABLE target_artifacts (
    -- The files a target produces, such as its library or program.
    id INTEGER PRIMARY KEY,
    target_fact_id INTEGER NOT NULL REFERENCES target_facts (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    path_id INTEGER NOT NULL REFERENCES paths (id),
    UNIQUE (target_fact_id, position)
);

CREATE TABLE target_edges (
    -- A dependency of one target on another target or on a link item that is no target.
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL REFERENCES target_edge_kinds (name),
    target_fact_id INTEGER NOT NULL REFERENCES target_facts (id), -- the dependent target
    dependency_fact_id INTEGER REFERENCES target_facts (id), -- the target it depends on; NULL for a fragment
    fragment TEXT, -- a link item that is no target, such as -lm
    backtrace_id INTEGER REFERENCES backtraces (id), -- the call that declared it; NULL when CMake gave none
    CHECK (dependency_fact_id IS NOT NULL OR fragment IS NOT NULL)
);

CREATE TABLE tests (
    -- One test of the listing of ctest --show-only=json-v1, in the order of the listing. A name
    -- is not unique: CMake refuses a second add_test of a name only in the same directory,
    -- and ctest lists and runs tests of one name from two directories.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    config TEXT CHECK (config <> ''), -- the configuration the test is defined for; NULL when the listing gives none
    program_path_id INTEGER REFERENCES paths (id), -- the first word of the command when it is an absolute path
    working_dir_path_id INTEGER REFERENCES paths (id), -- from the WORKING_DIRECTORY property
    defined_at_backtrace_id INTEGER REFERENCES backtraces (id) -- the add_test call
);

CREATE TABLE test_args (
    -- The command of a test. A test without a command has no rows.
    id INTEGER PRIMARY KEY,
    test_id INTEGER NOT NULL REFERENCES tests (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    arg TEXT NOT NULL,
    UNIQUE (test_id, position)
);

CREATE TABLE test_properties (
    -- Every property of a test as the listing gives it, such as TIMEOUT or LABELS.
    id INTEGER PRIMARY KEY,
    test_id INTEGER NOT NULL REFERENCES tests (id),
    name TEXT NOT NULL,
    value_json TEXT NOT NULL, -- the value as JSON; read it with json_extract
    UNIQUE (test_id, name)
);

-- The execution graph. Nodes and edges are made by the core (plugin_id NULL) or by a plugin.

CREATE TABLE plugins (
    -- One plugin chosen for the report, and how its run ended.
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE, -- the plugin id, such as clang
    version TEXT NOT NULL, -- the version that ran
    status TEXT NOT NULL REFERENCES plugin_statuses (name),
    elapsed_ms BIGINT NOT NULL CHECK (elapsed_ms = CAST(elapsed_ms AS BIGINT) AND elapsed_ms >= 0), -- wall time it took
    message TEXT CHECK (message <> ''), -- why it failed; NULL when it finished
    CHECK ((status = 'ok') = (message IS NULL))
);

CREATE TABLE nodes (
    -- Every node of the graph. Its attributes are in the table of its type: actions, files,
    -- targets or resources. The report writer writes one row there for each node here.
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL REFERENCES node_types (name),
    key TEXT NOT NULL UNIQUE, -- stable between two reports of one build, such as compile:app::@6890:source:a.c or file:build:app
    note TEXT, -- free text for a person; longpole never reads it
    plugin_id INTEGER REFERENCES plugins (id), -- the plugin that made the node; NULL for the core
    UNIQUE (id, type)
);

CREATE TABLE actions (
    -- An action node: something the build did. Its commands are those whose action_id is it,
    -- and its span runs from the earliest start to the latest end among them.
    node_id INTEGER PRIMARY KEY,
    node_type TEXT NOT NULL DEFAULT 'action' CHECK (node_type = 'action'),
    kind TEXT NOT NULL REFERENCES action_kinds (name),
    session_id INTEGER NOT NULL REFERENCES sessions (id), -- the session its commands ran in
    outcome TEXT NOT NULL DEFAULT 'executed' REFERENCES outcomes (name),
    placement TEXT NOT NULL DEFAULT 'local' REFERENCES placements (name),
    test_id INTEGER REFERENCES tests (id), -- for a test: the first row of its name in the listing; NULL when the listing lacks it
    passed INTEGER CHECK (passed IN (0, 1)), -- for a test: 1 when its last run exited with 0
    FOREIGN KEY (node_id, node_type) REFERENCES nodes (id, type),
    CHECK (kind = 'test' OR (test_id IS NULL AND passed IS NULL))
);

CREATE TABLE action_phases (
    -- Time an action spent in a phase, as remote execution reports it. No rows when nothing did.
    id INTEGER PRIMARY KEY,
    action_id INTEGER NOT NULL REFERENCES actions (node_id),
    phase TEXT NOT NULL REFERENCES phase_names (name),
    duration_ms BIGINT NOT NULL CHECK (duration_ms = CAST(duration_ms AS BIGINT) AND duration_ms >= 0),
    UNIQUE (action_id, phase)
);

CREATE TABLE files (
    -- A file node: a file the build read or wrote. Its size is in command_outputs.
    node_id INTEGER PRIMARY KEY,
    node_type TEXT NOT NULL DEFAULT 'file' CHECK (node_type = 'file'),
    path_id INTEGER NOT NULL UNIQUE REFERENCES paths (id),
    generated INTEGER NOT NULL CHECK (generated IN (0, 1)), -- 1 when the build produces it
    FOREIGN KEY (node_id, node_type) REFERENCES nodes (id, type)
);

CREATE TABLE targets (
    -- A target node: a CMake target, with its facts in target_facts.
    node_id INTEGER PRIMARY KEY,
    node_type TEXT NOT NULL DEFAULT 'target' CHECK (node_type = 'target'),
    target_fact_id INTEGER NOT NULL UNIQUE REFERENCES target_facts (id),
    FOREIGN KEY (node_id, node_type) REFERENCES nodes (id, type)
);

CREATE TABLE resources (
    -- A resource node: a shared capacity an action holds while it runs, such as a job pool.
    node_id INTEGER PRIMARY KEY,
    node_type TEXT NOT NULL DEFAULT 'resource' CHECK (node_type = 'resource'),
    name TEXT NOT NULL UNIQUE, -- such as a Ninja pool
    capacity BIGINT CHECK (capacity = CAST(capacity AS BIGINT) AND capacity >= 1), -- how many actions may hold it at once; NULL when unknown
    FOREIGN KEY (node_id, node_type) REFERENCES nodes (id, type)
);

-- The commands, facts of the build that come after the nodes because each names its action.

CREATE TABLE commands (
    -- One command CMake launched and timed: one instrumentation snippet.
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE, -- <session kind>:<n>, n counting the commands of the session in start order
    session_id INTEGER NOT NULL REFERENCES sessions (id),
    role TEXT NOT NULL REFERENCES roles (name),
    command_line TEXT, -- exactly as CMake wrote it, which is not shell-quoted; NULL for the build role
    working_dir_path_id INTEGER NOT NULL REFERENCES paths (id),
    result BIGINT CHECK (result = CAST(result AS BIGINT)), -- exit code; NULL when CMake could not tell
    start_ms BIGINT NOT NULL CHECK (start_ms = CAST(start_ms AS BIGINT) AND start_ms >= 0),
    duration_ms BIGINT NOT NULL CHECK (duration_ms = CAST(duration_ms AS BIGINT) AND duration_ms >= 0), -- wall-clock time
    target_name TEXT, -- the target as the snippet names it; NULL for a command of no target
    source_path_id INTEGER REFERENCES paths (id), -- the source of a compile
    language TEXT, -- as the snippet spells it, such as C++
    config TEXT CHECK (config <> ''), -- build configuration; NULL when empty or not given
    test_name TEXT, -- the test of a test command
    stdout TEXT, -- what the command printed, when CMake kept it
    stderr TEXT,
    action_id INTEGER REFERENCES actions (node_id) -- the action of the graph it belongs to; NULL for a wrapper such as cmakeBuild
);

CREATE TABLE command_args (
    -- The command line split into words. The split is a guess for display: CMake does not
    -- quote the line, so read command_line for facts. A command without a line has no rows.
    id INTEGER PRIMARY KEY,
    command_id INTEGER NOT NULL REFERENCES commands (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    arg TEXT NOT NULL,
    UNIQUE (command_id, position)
);

CREATE TABLE command_outputs (
    -- The files a command wrote, in the order the snippet lists them.
    id INTEGER PRIMARY KEY,
    command_id INTEGER NOT NULL REFERENCES commands (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    path_id INTEGER NOT NULL REFERENCES paths (id),
    size_bytes BIGINT NOT NULL CHECK (size_bytes = CAST(size_bytes AS BIGINT) AND size_bytes >= 0), -- as measured when the command ended
    UNIQUE (command_id, position)
);

CREATE TABLE command_metrics (
    -- Resource usage of the child processes of a command, as the kernel reported it.
    command_id INTEGER PRIMARY KEY REFERENCES commands (id),
    max_rss_kib BIGINT NOT NULL CHECK (max_rss_kib = CAST(max_rss_kib AS BIGINT) AND max_rss_kib >= 0), -- peak resident set size
    user_time_us BIGINT NOT NULL CHECK (user_time_us = CAST(user_time_us AS BIGINT) AND user_time_us >= 0), -- CPU time in user mode
    system_time_us BIGINT NOT NULL CHECK (system_time_us = CAST(system_time_us AS BIGINT) AND system_time_us >= 0) -- CPU time in the kernel
);

CREATE TABLE command_host_load (
    -- Memory and load of the whole machine around a command, not of the command itself.
    command_id INTEGER PRIMARY KEY REFERENCES commands (id),
    memory_used_before_kib REAL NOT NULL CHECK (memory_used_before_kib = CAST(memory_used_before_kib AS REAL) AND memory_used_before_kib >= 0),
    memory_used_after_kib REAL NOT NULL CHECK (memory_used_after_kib = CAST(memory_used_after_kib AS REAL) AND memory_used_after_kib >= 0),
    load_average_before REAL CHECK (load_average_before = CAST(load_average_before AS REAL) AND load_average_before >= 0), -- one-minute load average; NULL when CMake wrote null, as on an idle machine
    load_average_after REAL CHECK (load_average_after = CAST(load_average_after AS REAL) AND load_average_after >= 0)
);

CREATE TABLE command_extra (
    -- Snippet fields this longpole has no column for, such as those of a newer CMake.
    id INTEGER PRIMARY KEY,
    command_id INTEGER NOT NULL REFERENCES commands (id),
    name TEXT NOT NULL, -- the field name in the snippet
    value_json TEXT NOT NULL, -- the value as JSON; read it with json_extract
    UNIQUE (command_id, name)
);

-- The edges of the graph, and what longpole and the plugins add to the graph.

CREATE TABLE edges (
    -- Every edge of the graph, at most one per type, source and target. The node types of the
    -- ends are copied here so that edge_ends can refuse an edge between the wrong types.
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL REFERENCES edge_types (name),
    source_id INTEGER NOT NULL, -- the node the edge leaves
    source_type TEXT NOT NULL,
    target_id INTEGER NOT NULL, -- the node the edge enters
    target_type TEXT NOT NULL,
    origin TEXT NOT NULL REFERENCES origins (name),
    reason_text TEXT NOT NULL CHECK (reason_text <> ''), -- why the edge exists, one sentence for a person
    reason_backtrace_id INTEGER REFERENCES backtraces (id), -- where its fact was declared, such as the add_test call
    note TEXT, -- free text for a person; longpole never reads it
    plugin_id INTEGER REFERENCES plugins (id), -- the plugin that made the edge; NULL for the core
    UNIQUE (type, source_id, target_id),
    UNIQUE (id, type),
    FOREIGN KEY (source_id, source_type) REFERENCES nodes (id, type),
    FOREIGN KEY (target_id, target_type) REFERENCES nodes (id, type),
    FOREIGN KEY (type, source_type, target_type)
        REFERENCES edge_ends (edge_type, source_type, target_type),
    CHECK (source_id <> target_id),
    CHECK (type <> 'waited_for' OR (plugin_id IS NULL AND origin = 'modeled'))
);

CREATE TABLE edge_reads (
    -- How the action of a reads edge read the file. The report writer gives every reads edge
    -- one row.
    edge_id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL DEFAULT 'reads' CHECK (edge_type = 'reads'),
    kind TEXT NOT NULL REFERENCES read_kinds (name),
    FOREIGN KEY (edge_id, edge_type) REFERENCES edges (id, type)
);

CREATE TABLE edge_waits (
    -- Why the source of a waited_for edge waited. The report writer gives every waited_for edge
    -- one row.
    edge_id INTEGER PRIMARY KEY,
    edge_type TEXT NOT NULL DEFAULT 'waited_for' CHECK (edge_type = 'waited_for'),
    cause TEXT NOT NULL REFERENCES wait_causes (name),
    FOREIGN KEY (edge_id, edge_type) REFERENCES edges (id, type)
);

CREATE TABLE edge_facts (
    -- The facts that make an edge true; the report writer gives each edge at least one. Each
    -- row points at one fact, in the column its fact_type names.
    id INTEGER PRIMARY KEY,
    edge_id INTEGER NOT NULL REFERENCES edges (id),
    position BIGINT NOT NULL CHECK (position = CAST(position AS BIGINT) AND position >= 0),
    fact_type TEXT NOT NULL REFERENCES fact_types (name),
    command_id INTEGER REFERENCES commands (id),
    target_fact_id INTEGER REFERENCES target_facts (id),
    target_edge_id INTEGER REFERENCES target_edges (id),
    test_id INTEGER REFERENCES tests (id),
    session_id INTEGER REFERENCES sessions (id),
    UNIQUE (edge_id, position),
    CHECK ((fact_type = 'command') = (command_id IS NOT NULL)),
    CHECK ((fact_type = 'target') = (target_fact_id IS NOT NULL)),
    CHECK ((fact_type = 'target_edge') = (target_edge_id IS NOT NULL)),
    CHECK ((fact_type = 'test') = (test_id IS NOT NULL)),
    CHECK ((fact_type = 'session') = (session_id IS NOT NULL))
);

CREATE TABLE ext (
    -- Data a plugin keeps on one node or one edge, at most one entry per plugin and element.
    -- Its shape is the plugin's own; read it with json_extract.
    id INTEGER PRIMARY KEY,
    node_id INTEGER REFERENCES nodes (id),
    edge_id INTEGER REFERENCES edges (id),
    plugin_id INTEGER NOT NULL REFERENCES plugins (id),
    data TEXT NOT NULL CHECK (data LIKE '{%}'), -- a JSON object, which the report writer serializes; SQL has no portable check that text is valid JSON
    CHECK ((node_id IS NULL) <> (edge_id IS NULL)),
    UNIQUE (node_id, plugin_id),
    UNIQUE (edge_id, plugin_id)
);

CREATE TABLE warnings (
    -- What longpole noticed while it wrote the report: wrong, but not fatal. Ids follow the
    -- order the warnings were raised in.
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL REFERENCES warning_sources (name),
    session_id INTEGER REFERENCES sessions (id), -- the session a capture warning was stored with
    plugin_id INTEGER REFERENCES plugins (id), -- the plugin that raised it
    text TEXT NOT NULL CHECK (text <> ''),
    CHECK ((source = 'plugin') = (plugin_id IS NOT NULL)),
    CHECK (source <> 'capture' OR session_id IS NOT NULL)
);

-- Indexes for the steps that build the graph and for the usual walks of a client: the
-- commands of an action, the writers and readers of a file, the edges in and out of a node.
CREATE INDEX commands_by_action ON commands (action_id);
CREATE INDEX commands_by_session ON commands (session_id);
CREATE INDEX commands_by_source ON commands (source_path_id);
CREATE INDEX command_outputs_by_path ON command_outputs (path_id);
CREATE INDEX target_sources_by_path ON target_sources (path_id);
CREATE INDEX target_artifacts_by_path ON target_artifacts (path_id);
CREATE INDEX target_edges_by_target ON target_edges (target_fact_id);
CREATE INDEX edges_by_source ON edges (source_id, type);
CREATE INDEX edges_by_target ON edges (target_id, type);
CREATE INDEX edge_facts_by_command ON edge_facts (command_id);
