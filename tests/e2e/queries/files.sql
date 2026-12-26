-- Every file node by key: whether the build makes it, and the plugin that added it.
SELECT n.key, f.generated, plugin.name AS plugin
FROM files f
JOIN nodes n ON n.id = f.node_id
LEFT JOIN plugins plugin ON plugin.id = n.plugin_id
ORDER BY n.key;
