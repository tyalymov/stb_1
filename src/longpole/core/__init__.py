"""The core of longpole: builds the execution graph of a run and analyses it.

``analyze`` always runs the core, in a fixed order: :func:`.graph.build` turns
the facts of the run into the graph of actions, targets and files, then the
selected plugins add to it, then :func:`.analysis.run` adds what each action
waited for and writes the core sections of the report. The core is not a
plugin: it cannot be selected or left out, and an error in it stops ``analyze``.
"""

from __future__ import annotations

from longpole import database
from longpole.core.actions import add_actions, add_targets
from longpole.core.edges import add_edges
from longpole.database import Connection


def build(conn: Connection) -> None:
    """Write the graph of the core over the facts in the report, its steps in a fixed order.

    The facts must be written already. The steps run in one transaction, so a
    step that raises, which is a bug of longpole, leaves no part of the graph.
    """
    with database.transaction(conn):
        add_actions(conn)
        add_targets(conn)
        add_edges(conn)
