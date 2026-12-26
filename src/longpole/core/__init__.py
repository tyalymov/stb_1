"""The core of longpole: the graph of actions, targets and files over the facts of a report.

:func:`build` runs on a report that :func:`longpole.facts.write_facts` has
filled. In one transaction it groups the commands into actions and gives every
target a node (:mod:`.actions`), then adds the file nodes and the edges between
all of them (:mod:`.edges`). The plugins run after it and add to the graph;
:func:`.schedule.add_waits` runs last, since its ``waited_for`` edges read
what the plugins added too. The core is not a plugin: it cannot be selected or
left out, and an error in it is a bug of longpole that leaves no report.

Example, a run whose target ``a`` (``a::@1``) compiled ``a.c`` into ``a.o``
(``build:1``) and linked ``liba.a`` (``build:2``), its File API artifact:

    core.build(conn)
    database.read(conn, "SELECT e.type, s.key, t.key FROM edges e"
                        " JOIN nodes s ON s.id = e.source_id"
                        " JOIN nodes t ON t.id = e.target_id ORDER BY e.id")
    # rows=[("belongs_to", "compile:a::@1:source:a.c", "target:a::@1"),
    #       ("belongs_to", "link:a::@1", "target:a::@1"),
    #       ("writes", "compile:a::@1:source:a.c", "file:build:a.o"),
    #       ("writes", "link:a::@1", "file:build:liba.a"),
    #       ("reads", "file:source:a.c", "compile:a::@1:source:a.c"),
    #       ("artifact_of", "file:build:liba.a", "target:a::@1"),
    #       ("reads", "file:build:a.o", "link:a::@1")]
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
