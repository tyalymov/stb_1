-- The targets, slowest first by the time of the commands of their actions, tests left
-- out, with how many actions of each kind they have. Only the order rests on time.
SELECT tf.name AS target, tf.type,
       count(DISTINCT CASE WHEN a.kind = 'compile' THEN a.node_id END) AS compiles,
       count(DISTINCT CASE WHEN a.kind = 'link' THEN a.node_id END) AS links,
       count(DISTINCT CASE WHEN a.kind = 'custom' THEN a.node_id END) AS customs
FROM edges e
JOIN actions a ON a.node_id = e.source_id
JOIN commands c ON c.action_id = a.node_id
JOIN targets t ON t.node_id = e.target_id
JOIN target_facts tf ON tf.id = t.target_fact_id
WHERE e.type = 'belongs_to' AND a.kind <> 'test'
GROUP BY tf.id
ORDER BY sum(c.duration_ms) DESC, tf.name;
