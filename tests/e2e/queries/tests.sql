-- The tests by name: those of the listing, with where add_test was called and the action
-- that ran each, then the actions tied to no listed test. Such a row has listed 1 when the
-- listing has the name, as for a shared name or another configuration. runs counts the
-- commands, which ctest --repeat makes more of, and result is the exit code of the last.
WITH ran AS (
  SELECT a.node_id, n.key, a.test_id, a.outcome, latest.test_name, latest.config,
         latest.result,
         (SELECT count(*) FROM commands c WHERE c.action_id = a.node_id) AS runs,
         (SELECT group_concat(tf.name, ' ' ORDER BY tf.name)
          FROM edges e
          JOIN targets t ON t.node_id = e.target_id
          JOIN target_facts tf ON tf.id = t.target_fact_id
          WHERE e.source_id = a.node_id AND e.type = 'belongs_to') AS targets
  FROM actions a
  JOIN nodes n ON n.id = a.node_id
  JOIN commands latest
    ON latest.id = (SELECT max(c.id) FROM commands c WHERE c.action_id = a.node_id)
  WHERE a.kind = 'test')
SELECT t.name, t.config, 1 AS listed,
       (SELECT p.path || ':' || fr.line || ' ' || fr.command
        FROM frames fr JOIN paths p ON p.id = fr.path_id
        WHERE fr.backtrace_id = t.defined_at_backtrace_id AND fr.position = 0) AS defined_at,
       ran.key AS action, ran.runs, ran.result, ran.outcome, ran.targets
FROM tests t
LEFT JOIN ran ON ran.test_id = t.id
UNION ALL
SELECT ran.test_name, ran.config,
       EXISTS (SELECT 1 FROM tests t WHERE t.name = ran.test_name), NULL,
       ran.key, ran.runs, ran.result, ran.outcome, ran.targets
FROM ran
WHERE ran.test_id IS NULL
ORDER BY 1, 2, 4, 5;
