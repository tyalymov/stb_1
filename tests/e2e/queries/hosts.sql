-- Each session in the order it ran, whether the index described its machine, and whether
-- the core count is known (never the values, as they belong to the machine of the run).
SELECT s.kind, h.id IS NOT NULL AS has_host, h.logical_cpus IS NOT NULL AS has_logical_cpus
FROM sessions s
LEFT JOIN hosts h ON h.id = s.host_id
ORDER BY s.id;
