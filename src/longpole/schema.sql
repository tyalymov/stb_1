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
-- Times are integer milliseconds since the Unix epoch, and each column with a unit carries it
-- in its name (_ms, _kib, _us, _bytes). The comments inside each CREATE TABLE stay in
-- sqlite_master, so the database describes itself.

CREATE TABLE meta (
    -- The report itself: always exactly one row.
    id INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version INTEGER NOT NULL CHECK (schema_version = 1), -- version of this schema; a reader refuses another
    longpole_version TEXT NOT NULL, -- the longpole that wrote the report
    created_ms INTEGER NOT NULL CHECK (created_ms >= 0), -- when the report was written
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
    ('cmakeInstall', 'A cmake --install run that encloses the install scripts. When no install command was recorded, it is the install action.'),
    ('install', 'One install script that cmake --install ran.'),
    ('ctest', 'A ctest run that encloses the tests. It makes no action.'),
    ('test', 'One test that ctest ran.');

INSERT INTO action_kinds (name, description) VALUES
    ('compile', 'The compile of one source of one target: the commands of a session with that target and source.'),
    ('link', 'The link of one target: the link command and the archive steps around it.'),
    ('custom', 'A custom command, keyed by the files it produces. One without outputs is one action per command.'),
    ('test', 'One test, keyed by its name.'),
    ('install', 'The install of the build tree, one per install session.');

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
