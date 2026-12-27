"""Exceptions longpole raises on purpose.

Every error a user can hit is a :class:`LongpoleError`, with a message
that says what happened and what to do about it. ``main`` logs the message and
exits with 1, whatever the class; the classes exist so callers can catch one
kind of failure and let the rest through.
"""

from __future__ import annotations


class LongpoleError(Exception):
    """Base of every expected failure."""


class SnippetFormatError(LongpoleError):
    """An instrumentation snippet file cannot be read as v1 data."""


class CMakeToolError(LongpoleError):
    """Listing the tests of a build tree failed."""


class FileApiError(LongpoleError):
    """A CMake File API reply cannot be read."""


class StoreFormatError(LongpoleError):
    """The store is not laid out as ``docs/store-format.md`` describes, or cannot be read."""


class PluginError(LongpoleError):
    """A selection of plugins cannot be used, or a running plugin did what it may not.

    The command is refused when a selected plugin cannot be imported, is a
    class or lacks an attribute the API asks for, has an id other than its
    entry point name, was written for another plugin API version, or is
    provided by several packages. These messages name the plugin.

    The context of a running plugin raises it too, for a write the report
    refuses.
    """


class QueryError(LongpoleError):
    """An SQL statement on a report cannot run, and changed nothing.

    Raised for a statement that is not valid SQL, names a table or column the
    schema lacks, is more than one statement, or does more than read where
    only reading is allowed.
    """
