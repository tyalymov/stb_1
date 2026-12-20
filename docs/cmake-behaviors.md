# Observed CMake instrumentation behaviour

The `cmake-instrumentation(7)` manual leaves several practical questions
open. This page records what CMake actually does, as pinned by
`tests/test_cmake_behaviors.py` and the fixture tests. When a new release
changes one of these, the test fails and this table gets a new row.

Observed on 2026-10-31, macOS 26 (arm64), Ninja generator, CMake 4.3.6,
4.4.4, 4.4.5 and 4.5.0-rc2. All rows held on every version unless noted.
On 2026-12-17 the behaviour tests also passed on CMake 4.5.1.
Rows 14 to 16 were observed on 2026-12-16 on the same machine with CMake 4.3.4,
4.4.4 and 4.5.1. Row 17 was observed on 2026-12-17 with the same three.

| # | Question | Observation | What longpole does about it |
|---|----------|-------------|-----------------------------|
| 1 | What is one snippet? | One launched command. A custom command with two `COMMAND` entries yields two `custom` snippets. | `core.actions` groups commands into actions by target and output, and never assumes one snippet per CMake-level step. |
| 2 | How many link snippets per target? | Under Ninja a static library is created by four commands, `cmake -E rm -f`, `ar`, `ranlib` and `cmake -E touch`, so it yields four `link` snippets, not two (checked on 2026-12-17 with CMake 4.4.4, macOS). Under Unix Makefiles it yields two, `ar` and `ranlib`. Shared libraries and executables yield one. | Same as above: the link action's weight is its span, and the report also gives the sum of its link snippets. |
| 3 | Where do configure and generate snippets go? | They are written before any hook fires and land in whichever index comes first. Without a `postGenerate` hook the `postCMakeBuild` index carries them. | `capture` sorts snippets by role, so `configure` and `generate` go to the `configure/` of their key whichever index carries them. `enable` registers `postGenerate` all the same, so the File API reply is copied right after the generate. |
| 4 | Does a query written after generate take effect on the next build? | Halfway. `cmake --build` reads the query, fires `postCMakeBuild` and runs the callback, but the index holds only a `cmakeBuild` snippet. Compile, link and custom steps appear only after a reconfigure, because the recording launcher is written into the build system at generate time. | The `cmakeBuild` snippet of such a tree names no content file, so it has no configure key: `capture` stores nothing and warns that the tree needs one more configure. After that configure, builds land under its key with all their steps. |
| 5 | Does CMake regenerate when a query appears? | No. The build output shows no re-run and no new configure or generate snippets. | Tell the user to reconfigure; nothing else works. |
| 6 | Does ctest need `CTEST_USE_INSTRUMENTATION`? | No. With a plain query, `ctest` writes one `ctest` snippet per run and one `test` snippet per test and fires `postCTest`. The variable is only for CDash dashboard mode. | Nothing to set; register `postCTest`. |
| 7 | What happens with hooks but no callbacks? | CMake indexes at the hook and deletes the index and snippets unread. | Never write a query with hooks and an empty callback list. |
| 8 | What happens with no hooks at all? | Snippets accumulate and nothing deletes them: twelve after the first chain build, one more `cmakeBuild` after a no-op rebuild. | This is the basis of a pull mode, if one is ever needed. |
| 9 | Which hooks fire inside `cmake --workflow`? | The per-step hooks fire as usual: `postGenerate`, `postCMakeBuild`, `postCTest` each get their own index. `postCMakeWorkflow` then fires with an empty index because every snippet was already consumed. | Each step's operations are stored from its own index; the empty `postCMakeWorkflow` index stores nothing. |
| 10 | What does `cmake --install` record? | `postCMakeInstall` fires with a single `cmakeInstall` snippet. The per-script `install` role from the manual did not appear for a project with one install rule. | Expect install time at the `cmakeInstall` level only. |
| 11 | What does `postGenerate` carry? | Exactly two snippets: `configure` and `generate`. | Use it for configure-time reporting. |
| 12 | Which data version does each line write? | 4.3 writes 1.0, 4.4 writes 1.1, 4.5 writes 1.2 (4.5.0-rc2 and 4.5.1). The index carries the same version as the snippets. | The reader keys its handling on the snippet version, not on the CMake version string. |
| 13 | Which file marks the last generate? | `CMakeCache.txt` is left untouched by a reconfigure that changes nothing; `CMakeFiles/cmake.check_cache` is rewritten by every generate. | Nothing since 2026-11-11: longpole no longer compares timestamps. Kept as a fact for anyone who needs the generate time. |
| 14 | What happens with an option or minor CMake does not know? | An unknown option under a minor the CMake knows stops the configure with "Not a valid option". A query for a minor newer than the CMake knows is ignored whole: no hook fires. Which options are valid depends on the CMake version (`captureOutput` and `compileTrace` from 4.4, `processMetrics` from 4.5). `compileTrace` does not add `-ftime-trace`; `traceFile` is null unless the project passes the flag. | `enable` asks for the minor written by the CMake that configured the tree (`CMAKE_COMMAND` in the cache; the one on PATH before the first configure) and lists every option that minor accepts, never the CDash ones. |
| 15 | Can a callback run `ctest` on the tree it was called for? | No. `ctest --show-only` started from a callback never returns, on 4.3, 4.4 and 4.5: with `postCTest` registered it waits on `.cmake/instrumentation/v1/.index.lock`, which the running indexing holds. | The callback copies every `CTestTestfile.cmake` into a temporary tree with the same layout, lists that with `ctest --show-only=json-v1`, and puts the build tree's path back into the answer. |
| 16 | Does `ctest --show-only` give a test's command before the build? | No. A test whose program does not exist yet has no `command` in the listing; after the build it has. | The tests are listed at `postGenerate` and again at `postCMakeBuild`; the later listing is the complete one. |
| 17 | Does a query from `cmake_instrumentation()` take effect at once? | Yes, in the configure that makes the call. The query goes to `query/generated/`, `postGenerate` fires in that configure with its `configure` and `generate` snippets, and the first build fires `postCMakeBuild` with the `custom`, `compile` and `link` snippets. A File API query from `cmake_file_api(QUERY ...)` is a shared one: its answers, such as `codemodel-v2`, are listed at the top of the index's `reply`, not under a client. A configure without the calls, removed or switched off with a variable, deletes the generated query and empties the File API reply; the next build runs no callback. Data files already written stay. | The CMake module registers in the configure that includes it, and `fileapi.read_reply` accepts both reply forms. A tree whose module is switched off keeps its old captures and records nothing new. |

To rerun the observations:

```sh
uv run pytest tests/test_cmake_behaviors.py
```

They run against the `cmake` on `PATH`, or the one `LONGPOLE_CMAKE` points
to. CI runs them on every release line in its matrix
(`.github/workflows/ci.yml`), which is where a new release shows up first.
