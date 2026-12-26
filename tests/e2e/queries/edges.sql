-- Every edge, by type and the keys of its ends: how it is known, the read kind of a read
-- and the cause of a wait, why it holds, the facts that make it true in the order the
-- edge keeps them, the first frame of its backtrace, and the plugin that made it. The
-- reason of a plugin's edge is left out, as it may quote what the plugin measured, such
-- as the time clang's trace gives a header; the plugin's own queries pin the rest.
WITH fact (edge_id, position, text) AS (
  SELECT f.edge_id, f.position,
         CASE f.fact_type
           WHEN 'command' THEN 'command:' || c.key
           WHEN 'target' THEN 'target:' || tf.name
           WHEN 'target_edge' THEN 'target_edge:' || dependent.name || ' ' || te.kind || ' '
                                   || COALESCE(dependency.name, te.fragment)
           WHEN 'test' THEN 'test:' || t.name
           WHEN 'session' THEN 'session:' || s.kind
         END
  FROM edge_facts f
  LEFT JOIN commands c ON c.id = f.command_id
  LEFT JOIN target_facts tf ON tf.id = f.target_fact_id
  LEFT JOIN target_edges te ON te.id = f.target_edge_id
  LEFT JOIN target_facts dependent ON dependent.id = te.target_fact_id
  LEFT JOIN target_facts dependency ON dependency.id = te.dependency_fact_id
  LEFT JOIN tests t ON t.id = f.test_id
  LEFT JOIN sessions s ON s.id = f.session_id)
SELECT e.type, source.key AS source, target.key AS target, e.origin, r.kind AS read_kind,
       w.cause, CASE WHEN e.plugin_id IS NULL THEN e.reason_text END AS reason,
       (SELECT group_concat(fact.text, '; ' ORDER BY fact.position)
        FROM fact WHERE fact.edge_id = e.id) AS facts,
       (SELECT p.path || ':' || fr.line || ' ' || fr.command
        FROM frames fr JOIN paths p ON p.id = fr.path_id
        WHERE fr.backtrace_id = e.reason_backtrace_id AND fr.position = 0) AS at,
       plugin.name AS plugin
FROM edges e
JOIN nodes source ON source.id = e.source_id
JOIN nodes target ON target.id = e.target_id
LEFT JOIN edge_reads r ON r.edge_id = e.id
LEFT JOIN edge_waits w ON w.edge_id = e.id
LEFT JOIN plugins plugin ON plugin.id = e.plugin_id
ORDER BY e.type, source.key, target.key;
