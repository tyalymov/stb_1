-- The warnings in the order they were raised, with the plugin or session they name.
SELECT w.source, p.name AS plugin, s.kind AS session, w.text
FROM warnings w
LEFT JOIN plugins p ON p.id = w.plugin_id
LEFT JOIN sessions s ON s.id = w.session_id
ORDER BY w.id;
