-- The actions that belong to no target.
SELECT n.key, a.kind
FROM actions a
JOIN nodes n ON n.id = a.node_id
WHERE NOT EXISTS (SELECT 1 FROM edges e WHERE e.source_id = a.node_id AND e.type = 'belongs_to')
ORDER BY n.key;
