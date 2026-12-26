-- Every action by session and key: the targets it belongs to, how and where it ran,
-- its commands, and the plugin that added it.
SELECT s.kind AS session, n.key, a.kind,
       (SELECT group_concat(tf.name, ' ' ORDER BY tf.name)
        FROM edges e
        JOIN targets t ON t.node_id = e.target_id
        JOIN target_facts tf ON tf.id = t.target_fact_id
        WHERE e.source_id = a.node_id AND e.type = 'belongs_to') AS targets,
       a.outcome, a.placement,
       (SELECT group_concat(c.key, ' ' ORDER BY c.id)
        FROM commands c WHERE c.action_id = a.node_id) AS commands,
       plugin.name AS plugin
FROM actions a
JOIN nodes n ON n.id = a.node_id
JOIN sessions s ON s.id = a.session_id
LEFT JOIN plugins plugin ON plugin.id = n.plugin_id
ORDER BY s.id, n.key;
