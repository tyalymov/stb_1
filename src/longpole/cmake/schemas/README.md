# Vendored CMake instrumentation schemas

`query-v1-schema.json`, `index-v1-schema.json` and `snippet-v1-schema.json`
are copied unchanged from the CMake repository,
`Help/manual/instrumentation/`, at the tag recorded in `VERSION`. The
snippet schema accepts every v1 data version (1.0, 1.1 and 1.2) through a
`oneOf`, so one copy covers CMake 4.3 through 4.5.

Refresh with `scripts/refresh-schemas.sh [tag]` and commit the result.

Only the tests read these files: `tests/support/schemas.py` checks what CMake
writes against them, from the installed package, without the network.
longpole itself does not validate, so data of a CMake newer than the schemas
is still stored and read. The files stay in the package because the tests
load them from there.

The schemas are part of CMake and carry its BSD 3-Clause licence; the
licence text and copyright notice (CMake's `LICENSE.rst`) are reproduced in
`CMAKE-LICENSE.txt` next to them, as that licence requires.
