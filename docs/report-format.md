# Report format, version 1

`longpole analyze` reads an enriched run and writes `runs/<run-id>/report.json`
next to it. Export reads this file and nothing else, so a section carries
everything a renderer needs.
`src/longpole/schemas/report.schema.json` is the machine-readable form of this
page, and the tests check the writer against it.

## Shape

| Key | Meaning |
|-----|---------|
| `format_version` | `1`. A reader refuses any other number. |
| `run` | The identity of the run: `id`, `labels`, `tool_version`, `build_dir`, `source_dir`, `source_root`. Carried from `run.json`, so an exporter can name the run and resolve paths even when the summary section is missing. |
| `sections` | One entry per analyzer that succeeded, keyed by plugin id. |
| `plugins` | What each analyze plugin did: `id`, `version`, `status`, `elapsed_ms`, `message`, `warnings`. |
| `warnings` | What analyze noticed, for an export to show. |

The envelope is closed: the schema rejects unknown keys. The `plugins` and
`warnings` here belong to the analyze stage. The statuses of the earlier stages
stay in `run.json` and `enriched.json`.

A plugin that failed has an entry in `plugins` and no section, so a reader can
tell a failed analyzer from one that found nothing. Sections are written sorted
by id, so the same findings always give the same file.

## Sections

A section is `{"version": <integer>, "data": <JSON>}`.

`version` is the format version of that section's `data`, declared by the
analyzer. It is not the plugin version, which `plugins` already holds. A
renderer draws a section its own way only when it knows the version. Any other
section, and any section from a plugin it has never heard of, is shown as a
generic tree of its `data`. The shape of `data` is the analyzer's to document.

Paths inside a section are written the way `run.json` writes them: a root
(`source`, `build` or `external`) and a path under it. They are joined with the
`run` roots only when shown.

## Versioning

`format_version` changes when the envelope changes in a way an old reader would
misread. A new key is such a change, because the envelope is closed. A section's
`version` changes on its own, so one analyzer can move on without the others.
A reader of this version refuses a file with another `format_version` and says
which number it found.
