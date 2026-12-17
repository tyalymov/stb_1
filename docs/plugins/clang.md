# The clang plugin

How plugins work in general: [../plugins.md](../plugins.md).

`clang` shows where Clang spends its compile time and which headers cost the
most. It reads the `-ftime-trace` file of each compile. It is installed with
longpole but not built in, so you select it.

## Turn it on

1. Use CMake 4.4 or newer. `longpole enable` and the CMake module ask
   CMake for `compileTrace`, and CMake copies each compile's trace into the capture.
   Older CMake writes no trace file, and the section says so in a hint.
2. Pass `-ftime-trace` to Clang yourself, for example
   `-DCMAKE_CXX_FLAGS=-ftime-trace`. CMake never adds the flag. AppleClang
   accepts it too.
3. Add `clang` to the selection of every stage that reads it:

   ```console
   $ longpole enrich  --plugins "core.*,clang"
   $ longpole analyze --plugins "core.*,clang"
   $ longpole export  --plugins "core.*,clang"
   ```

`assemble` and `enable` need no mask, since `clang` has no capture hook.

The selection must include `core.*` at export too. `clang` requires
`core.actions`, an enrich plugin that has no analyze hook and so no record in
`report.json`. With `--plugins=clang` alone, export skips `clang` with
"needs core.actions, which has no record", exits with 1, and shows the section
as the generic tree. A fix needs the engine to know which plugins the report's
analyzers depended on; it was left out as not small.

## Granularity

Clang writes an include only when it took longer than
`-ftime-trace-granularity`, 500 microseconds by default. With the default, a
small project often has no include events, and the section then shows the hint
"the traces report include time but hold no include events". Lower the value
to see more headers.

`-ftime-trace-granularity=0` keeps every include, and the cost is large.
Measured on 200 translation units that include standard library headers:

| | Granularity 0 |
|---|---|
| enrich | 18 s, 1.4 GB peak memory |
| `enriched.json` | 147 MB, about 198,000 include edges |
| analyze | 10 s, 0.9 GB peak memory |

The default granularity keeps about a fifth of the include pairs. For a large
build use the default or a value of 100 to 500 microseconds; keep 0 for a
small project or a single target.

## What enrich writes

- `ext["clang"]` on each compile action: `compiler_us`, `frontend_us`,
  `backend_us`, `headers_us`, the number of `headers`, and every
  phase (`phases`: `name`, `us`, `count`; about 50 names per compile). A total the trace lacks is `null`.
- A `clang.header` node per header, shared by all compiles. Its id is
  `clang.header:<root>:<path>`, and `attrs.path` is the rooted path.
- A `clang.includes` edge from the compile action to each header it included,
  with origin `measured` and `ext["clang"]` of `us`, `self_us` and `count`.
  There are no edges between headers: which header pulls in which differs from
  compile to compile.

A trace that cannot be used is a warning: a missing file, bad JSON, a second
trace for one compile. The plugin fails only on its own bugs.

## The section

Analyze writes the section `clang`, version 1. All times are integer
microseconds.

| Key | Meaning |
|-----|---------|
| `traced`, `untraced` | Compile actions with and without a trace. |
| `headers` | Headers by total inclusive time, at most `--top`: `path`, `total_us`, `self_us`, `tus` (compiles in which the include survived the granularity), `max_us`, `worst` (action id of that compile). |
| `compiles` | Compiles by compiler time: `action`, `source`, `compiler_us`, `frontend_us`, `backend_us`, `headers_us`. |
| `phases` | Phases added up over all compiles: `name`, `us`, `count`. |
| `hints` | What to change when the section is empty or thin. |

`headers_us` is Clang's own total for includes (`Total Source`). Clang leaves
some includes out of it, so it need not equal the sum over the header edges.
A header that includes itself is counted once for the outermost entry.

The inclusive time of a header holds the time of the headers it includes, so
the `total_us` of different headers overlap and the column must not be added
up. `self_us` leaves out the headers a header includes directly, and does add
up. The time of a header is also taken from one trace to the next, so compare
ranks and ratios, not exact numbers.

Export draws the section as a table in the terminal and in Markdown. A section
of a version the plugin does not know is shown as a generic tree.
