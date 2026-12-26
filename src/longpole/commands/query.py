"""``longpole query``: run one SQL statement on a report and print its rows.

The command knows nothing of the store: it takes any report file and any
statement that only reads. The report is opened read-only and the statement
runs through :func:`longpole.database.read`, so a statement that would write,
attach another file or change the connection is refused before it runs. For a
new report:

    $ longpole query report.db "SELECT name, id FROM roles WHERE id < 3"
    name       id
    configure  1
    generate   2
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from longpole import database, output
from longpole.output import RowsFormat


def query(
    report: Path,
    sql: str,
    /,
    *,
    output_format: Annotated[RowsFormat, Parameter(name="--output-format")] = "table",
) -> int:
    """Run one SQL statement that only reads on a report, and print its rows.

    The output starts with a header row, also when no row matches. Values are
    never cut or wrapped; NULL is an empty cell, a blob is lowercase hex.

    Args:
        report: Report file to read.
        sql: One statement, such as SELECT or WITH; a write or a second statement is refused.
            A statement that starts with -, such as one that opens with a -- comment, needs
            -- before it, or it reads as an option.
        output_format: table (the default) for a terminal, json for a list of objects
            keyed by column name, csv for a spreadsheet.

    Raises:
        ReportFormatError: The report is missing, is not a report, or has another schema version.
        QueryError: The statement is not valid SQL, is more than one statement, or would
            do more than read, or json is asked for and two columns have the same name.
    """
    conn = database.open_read_only(report)
    try:
        found = database.read(conn, sql)
    finally:
        conn.close()
    output.rows(found, output_format)
    return 0
