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
    """The arguments parsed but make no sense together, e.g. ``store prune`` with no limit."""


class IndexFormatError(LongpoleError):
    """An instrumentation index file cannot be read as v1 data.

    Raised for a file that is not JSON or not an object, or whose fields do
    not have the types the v1 format promises.
    """


class SnippetFormatError(LongpoleError):
    """An instrumentation snippet file cannot be read as v1 data.

    Same contract as :class:`IndexFormatError`, for snippets.
    """


class CMakeToolError(LongpoleError):
    """Running ``ctest`` to list the tests of a build tree failed.

    Raised when it cannot be started, exits non-zero, times out or prints
    something that is not JSON.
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
    """A reference does not name exactly one stored operation or configure key.

    Raised for a prefix that matches nothing or several of them, a
    ``label:`` with no match, or ``latest`` in an empty store.
    """


class PluginError(LongpoleError):
    """A selection of plugins cannot be used, or a running plugin did what it may not.

    The command is refused when a selected plugin cannot be imported, is a
    class or lacks an attribute the API asks for, has an id other than its
    entry point name, was written for another plugin API version, or is
    provided by several packages. These messages name the plugin.

    The context of a running plugin raises it too: in analyze for what the
    graph refuses, in export for text the plugin may not draw.
    That fails the plugin, not the command.
    """


class ReportFormatError(LongpoleError):
    """A report cannot be read as one this longpole writes.

    Raised for a ``report.json`` that is not JSON, has another
    ``format_version``, or has a field of the wrong type or a missing one. Raised
    for a ``report.db`` that is missing, is not a SQLite file, or has no ``meta``
    row of the schema version this longpole writes.
    """


class QueryError(LongpoleError):
    """An SQL statement on a report cannot run, and changed nothing.

    Raised for a statement that is not valid SQL, names a table or column the
    schema lacks, is more than one statement, or does more than read where
    only reading is allowed.
    """
