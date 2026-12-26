-- The compiles, slowest first, with their source and its language. The time of an
-- action is the sum of its commands, so a module compile adds its scan and not the wait
-- between them. Only the order rests on time, and the launcher sleeps keep it apart.
SELECT n.key, src.root || ':' || src.path AS source, max(c.language) AS language
FROM actions a
JOIN nodes n ON n.id = a.node_id
JOIN commands c ON c.action_id = a.node_id
LEFT JOIN paths src ON src.id = c.source_path_id
WHERE a.kind = 'compile'
GROUP BY a.node_id
ORDER BY sum(c.duration_ms) DESC, n.key;
