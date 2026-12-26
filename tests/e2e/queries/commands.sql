-- Every command in the order of its key: what it was, what it wrote, how it exited.
SELECT s.kind AS session, c.key, c.role, c.target_name AS target, c.test_name AS test,
       src.root || ':' || src.path AS source,
       (SELECT group_concat(p.root || ':' || p.path, ' ' ORDER BY o.position)
        FROM command_outputs o JOIN paths p ON p.id = o.path_id
        WHERE o.command_id = c.id) AS outputs,
       c.result, c.command_line
FROM commands c
JOIN sessions s ON s.id = c.session_id
LEFT JOIN paths src ON src.id = c.source_path_id
ORDER BY c.id;
