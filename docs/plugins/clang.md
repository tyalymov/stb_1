# The clang plugin

How plugins work in general: [../plugins.md](../plugins.md).

`clang` reads the `-ftime-trace` file of each compile and adds what it
measured to the execution graph in `report.db`: the headers present in the
trace, and where Clang spent its time. It is installed with longpole and off by
default, so you select it.

## Turn it on

1. Use CMake 4.4 or newer. The CMake module asks CMake for
   `compileTrace`, and the callback stores each compile's trace
   with its build. Older CMake writes no trace file, and the plugin then
   warns.
2. Pass `-ftime-trace` to Clang yourself, in the flags of each language the
   project compiles, for example `-DCMAKE_C_FLAGS=-ftime-trace
   -DCMAKE_CXX_FLAGS=-ftime-trace`. CMake never adds the flag. AppleClang
   accepts it too. Clang keeps only includes that took longer than
   `-ftime-trace-granularity`, so not every header appears
   ([Granularity](#granularity)).
3. Select `clang` in `report`:

   ```console
   $ longpole report build/.longpole --plugin clang
   ```

`report` calls its `enrich` hook
([../plugins.md](../plugins.md#when-a-plugin-runs)). When it fails, nothing it added is
kept ([../plugins.md](../plugins.md#when-a-plugin-fails)).

## What the plugin adds to the graph

The plugin opens the trace the store keeps for each compile command
([../graph.md](../graph.md#compile-traces)) and writes:

- A `file` node for each header in a trace. A header in the source or
  the build tree is rooted there, so a header the build wrote is the node of
  that output. A header outside both trees, such as a system header, is rooted
  `external`.
- A `reads` edge of kind `discovered` from each header to each compile that
  read it. Its origin is `measured`, its fact is the command of the
  compile, and its reason names the command, the header and the trace:
  `build:3 included hdr.h (-ftime-trace)`. A header that is the compile's own
  source gets no edge, because the core already has that read as
  `explicit`. When a plugin that ran before has already added a `reads`
  edge for the pair, that edge stays as it is, without clang's times.
- The `ext` entry `clang` on each of those edges: `us`, `self_us` and `count`.
- The `ext` entry `clang` on each compile action: `compiler_us`, `frontend_us`,
  `backend_us`, `headers_us`, the number of `headers`, and every phase
  (`phases`: `name`, `us`, `count`). A total the trace lacks is `null`.

A header is a plain dependency of the compile in the graph. There are no
edges between headers: which header pulls in which differs from compile to
compile because of include guards.

longpole treats the `ext` entries of `clang` as opaque JSON
([../plugins.md](../plugins.md#ext)); a client reads them with
`json_extract`. All times in them are integer microseconds, as in the trace.
The `us` of a header is inclusive: it holds the time of the headers it
includes, so the `us` of different headers must not be added up. The
`self_us` of a header leaves out the headers it includes directly, and does
add up. `headers_us` is Clang's own total for includes (`Total Source`).
Clang leaves some includes out of it, so it need not equal the sum over the
edges. The time of a header also varies from one trace to the next, so compare
ranks and ratios, not exact numbers.

## What it changes in the waits

The schedule's file rule takes every `reads` edge
([../graph.md](../graph.md#waits)). So a compile that read a header the build
wrote waits for the command that wrote it, and the critical path can change.
Take the `codegen` test project, in which `main.c` includes `hdr.h`, a
custom command of the target `headers` writes `hdr.h`, and `uses_hdr` is
ordered after `headers` with `add_dependencies`. Without the plugin, the
compile waits for the custom command by the target rule, cause `order`:
`uses_hdr is ordered after headers (CMakeLists.txt:20 add_dependencies)`.
With the plugin and a trace that keeps every include, it waits by the file
rule, cause `data`:
`compile main.c reads hdr.h, written by custom command hdr.h`.

The plugin joins a relative header path to the working directory of the
compile. It roots a header as the compiler spelled it and resolves no
symlink, to keep the file system out of it. The
[recorded spellings of a root](../graph.md#paths) mean the same directory.
Header paths that differ only in that spelling, by `..` or by being relative
are one node and, for the times, one header. A header reached through any
other symlink, or spelled in a different case on macOS, is a node apart from
the output of the command that wrote it. Then the file rule does not find
that writer, and the compile waits by the target rule only.

## Granularity

Clang writes an include only when it took longer than
`-ftime-trace-granularity`, 500 microseconds by default. With the default, a
small project often has few include events or none. In the project above,
the default leaves no include of `hdr.h`, which takes a few microseconds.
The wait then stays on the target rule, and the plugin warns that the
traces hold no include events. Lower the value to see more headers.

The warning needs include time in the traces. Some traces of a small project
have no include total at all, and then the plugin adds no header and gives
no warning. If a build with `-ftime-trace` shows no `discovered` reads,
lower the value anyway.

`-ftime-trace-granularity=0` keeps every include, and every header a compile
read gets a `reads` edge. In the project above, the compile of `main.c`
then reads `hdr.h`. For a large build use the
default or a value of 100 to 500 microseconds; keep 0 for a small project or
a single target.

## Warnings

The plugin returns warnings, which go to the table `warnings` of `report.db`
with the source `plugin`, and to standard error. It fails only on its own bugs. These give a warning:

- a trace that cannot be used: a missing file, bad JSON, another format;
- a trace whose command belongs to no compile action, and a second trace of
  one compile;
- a relative header path when the compile has no directory to join it to;
- no trace at all, or include time in the traces but no include events.
  A trace with no include time gives no warning. The warnings say what to
  change:

  ```text
  no compile traces: pass -ftime-trace to Clang (for example in CMAKE_CXX_FLAGS) with CMake 4.4 or newer; the CMake module already asks for compileTrace
  the traces report include time but hold no include events: lower -ftime-trace-granularity (the default is 500 us)
  ```
