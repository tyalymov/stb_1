-- The sources of each target in the order the File API lists them: whether the build
-- generates them and their language.
SELECT tf.name AS target, p.root || ':' || p.path AS source, ts.generated, ts.language
FROM target_facts tf
JOIN target_sources ts ON ts.target_fact_id = tf.id
JOIN paths p ON p.id = ts.path_id
ORDER BY tf.name, tf.fileapi_id, ts.position;
