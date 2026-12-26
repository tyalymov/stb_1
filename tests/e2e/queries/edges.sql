-- Every edge but the waits, by type and the keys of its ends: how it is known, why it
-- holds, the facts that make it true, the first frame of its backtrace, and the plugin
-- that made it. Commands come in their order and the other facts by name, since CMake
-- does not keep the order of the dependencies of a target.
WITH fact (edge_id, fact_type, command_id, text) AS (
  SELECT f.edge_id, f.fact_type, c.id,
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
       e.reason_text AS reason,
       (SELECT group_concat(fact.text, '; ' ORDER BY fact.fact_type, fact.command_id, fact.text)
        FROM fact WHERE fact.edge_id = e.id) AS facts,
       (SELECT p.path || ':' || fr.line || ' ' || fr.command
        FROM frames fr JOIN paths p ON p.id = fr.path_id
        WHERE fr.backtrace_id = e.reason_backtrace_id AND fr.position = 0) AS at,
       plugin.name AS plugin
FROM edges e
JOIN nodes source ON source.id = e.source_id
JOIN nodes target ON target.id = e.target_id
LEFT JOIN edge_reads r ON r.edge_id = e.id
LEFT JOIN plugins plugin ON plugin.id = e.plugin_id
WHERE e.type <> 'waited_for'
ORDER BY e.type, source.key, target.key;
