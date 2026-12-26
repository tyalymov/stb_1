-- The custom commands, slowest first, with the targets they belong to and how they
-- ended. Only the order rests on time.
SELECT n.key,
       (SELECT group_concat(tf.name, ' ' ORDER BY tf.name)
        FROM edges e
        JOIN targets t ON t.node_id = e.target_id
        JOIN target_facts tf ON tf.id = t.target_fact_id
        WHERE e.source_id = a.node_id AND e.type = 'belongs_to') AS targets,
       a.outcome
FROM actions a
JOIN nodes n ON n.id = a.node_id
JOIN commands c ON c.action_id = a.node_id
WHERE a.kind = 'custom'
GROUP BY a.node_id
ORDER BY sum(c.duration_ms) DESC, n.key;
