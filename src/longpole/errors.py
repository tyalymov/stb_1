"""Exceptions longpole raises on purpose.

Every error a user can hit derives from :class:`LongpoleError`, with a message
that says what happened and what to do about it. ``main`` logs the message and
exits with 1, whatever the class; the classes exist so callers can catch one
kind of failure and let the rest through.
"""

from __future__ import annotations


class LongpoleError(Exception):
    """Base of every expected failure."""


class UsageError(LongpoleError):
    """The arguments parsed but make no sense together, e.g. ``runs prune`` with no limit."""


class SchemaError(LongpoleError):
    """A CMake instrumentation file does not match its published JSON schema.

    The message names the file kind, the offending location inside the
    document and the validator's complaint, so it can be shown as is.
    """


class IndexFormatError(LongpoleError):
    """An instrumentation index file cannot be read as v1 data.

    Raised for a file that is not JSON or not an object, or whose fields do
    not have the types the v1 format promises. Schema violations proper come
    as :class:`SchemaError`.
    """


class SnippetFormatError(LongpoleError):
    """An instrumentation snippet file cannot be read as v1 data.

    Same contract as :class:`IndexFormatError`, for snippets.
    """


class CMakeToolError(LongpoleError):
    """Running or reading the ``cmake`` executable failed.

    Raised when the binary cannot be started, exits non-zero, times out or
    prints something that is not the expected JSON or text.
    """


class FileApiError(LongpoleError):
    """A CMake File API reply cannot be read.

    Raised when a reply file is not JSON, is not an object, or lacks a field
    the codemodel object kind promises.
    """


class StoreFormatError(LongpoleError):
    """A file of the store does not have the layout ``docs/store-format.md`` describes.

    Raised for a ``manifest.json`` or ``tree.json`` that is not JSON, has a field
    of the wrong type or a missing one, or a manifest of another ``format_version``.
    """


class UnknownReferenceError(LongpoleError):
    """A reference does not name exactly one stored operation or run.

    Raised for a prefix that matches nothing or several of them, a
    ``label:`` with no match, or ``latest`` in an empty store.
    """


class PluginError(LongpoleError):
    """A selection of plugins cannot be used.

    Raised when a selected plugin cannot be imported, is a class or lacks an
    attribute the API asks for, has an id other than its entry point name,
    was written for another plugin API version, or is provided by several
    packages; and when the selection requires a plugin it does not contain
    or the requirements form a cycle. The message names the plugin.
    """


class RunFormatError(LongpoleError):
    """A ``run.json`` does not have the layout ``docs/run-format.md`` describes.

    Raised for a file that is not JSON, has another ``format_version``, or
    has a field of the wrong type or a missing one.
    """


class EnrichedFormatError(LongpoleError):
    """An ``enriched.json`` does not have the layout ``docs/enriched-format.md`` describes.

    Raised for a file that is not JSON, has another ``format_version``, or
    has a field of the wrong type or a missing one.
    """


class ReportFormatError(LongpoleError):
    """A ``report.json`` does not have the layout ``docs/report-format.md`` describes.

    Raised for a file that is not JSON, has another ``format_version``, or
    has a field of the wrong type or a missing one.
    """
