-- Each compile action with what the ext entry of the clang plugin holds: how many headers
-- it read besides its source, whether a compiler time was measured, and whether the trace
-- gave phases. The times themselves change from run to run. A compile without a trace has
-- no entry, so all three are empty.
SELECT n.key AS compile,
       json_extract(x.data, '$.headers') AS headers,
       json_extract(x.data, '$.compiler_us') > 0 AS compiler_timed,
       json_array_length(x.data, '$.phases') > 0 AS has_phases
FROM actions a
JOIN nodes n ON n.id = a.node_id
LEFT JOIN plugins p ON p.name = 'clang'
LEFT JOIN ext x ON x.node_id = a.node_id AND x.plugin_id = p.id
WHERE a.kind = 'compile'
ORDER BY n.key;
