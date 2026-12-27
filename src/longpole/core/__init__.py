"""The core of longpole, which builds the graph over the facts of a report: ``docs/graph.md``."""

from __future__ import annotations

from longpole import database
from longpole.core.actions import add_actions, add_targets
from longpole.core.edges import add_edges
from longpole.database import Connection


def build(conn: Connection) -> None:
    with database.transaction(conn):
        add_actions(conn)
        add_targets(conn)
        add_edges(conn)
