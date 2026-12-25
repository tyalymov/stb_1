# Recording the demo

`demo.tape` records the quickstart as `docs/demo.gif`: a project builds, the
status line appears, and `analyze` turns it into a report that shows the
critical path. The GIF is not kept in the repository.
Make it for a README or a release page, and again when the output changes.

## What is recorded

1. `longpole enable build` on a fresh tree of `tests/projects/chain`.
2. `cmake -S src -B build -G Ninja` and `cmake --build build`; the status line
   from the callback ends the build output.
3. `longpole analyze`. The report scrolls past the critical path table, and
   the recording pauses on its last screen: parallelism, sizes and tests.

The tape stops there. For a picture of the timeline, run
`longpole export --perfetto trace.json`, open the trace in
https://ui.perfetto.dev and take a screenshot.

Use a terminal 100 columns wide; the tables are laid out for that width.

## Tools

The recording is made with [vhs](https://github.com/charmbracelet/vhs),
which replays a script and writes a GIF, so two recordings of the same
script look the same. The script is `docs/demo.tape`:

```sh
brew install vhs            # or see the vhs README for other systems
cd docs && vhs demo.tape    # writes demo.gif next to it
```

The tape copies the chain test project into a temporary directory and sets
`CMAKE_CONFIG_DIR` there, so a user-level query on the recording machine does
not leak into the demo and the demo does not leave a query behind.

Keep the GIF under a couple of megabytes: 100 columns, 30 rows, a 4 s pause
on the analysis, and no idle time before the first command.
