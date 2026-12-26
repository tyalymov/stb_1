-- The files each target produces, as the File API lists them.
SELECT tf.name AS target, tf.type, tf.imported, p.root || ':' || p.path AS artifact
FROM target_facts tf
JOIN target_artifacts ta ON ta.target_fact_id = tf.id
JOIN paths p ON p.id = ta.path_id
ORDER BY tf.name, tf.fileapi_id, ta.position;
