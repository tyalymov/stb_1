-- The critical path of each session: the chain of waits whose actions add up to the
-- longest time, an action's time being the span of its commands. It walks every chain,
-- which is fine for small builds. The time is not selected; the order is the answer.
WITH RECURSIVE
span (action, session, ms, label) AS (
  SELECT a.node_id, a.session_id, MAX(c.start_ms + c.duration_ms) - MIN(c.start_ms), n.key
  FROM actions a
  JOIN nodes n ON n.id = a.node_id
  JOIN commands c ON c.action_id = a.node_id
  GROUP BY a.node_id, a.session_id, n.key),
wait (waiter, waited) AS (
  -- A wait on an action of an earlier session starts no chain of this one.
  SELECT e.source_id, e.target_id
  FROM edges e
  JOIN span w ON w.action = e.source_id
  JOIN span d ON d.action = e.target_id
  WHERE e.type = 'waited_for' AND w.session = d.session),
chain (session, last, total_ms, labels) AS (
  SELECT session, action, ms, label FROM span
  WHERE action NOT IN (SELECT waiter FROM wait)
  UNION ALL
  SELECT chain.session, wait.waiter, chain.total_ms + span.ms,
         chain.labels || ' -> ' || span.label
  FROM chain
  JOIN wait ON wait.waited = chain.last
  JOIN span ON span.action = wait.waiter),
ranked AS (
  SELECT session, total_ms, labels,
         ROW_NUMBER() OVER (PARTITION BY session ORDER BY total_ms DESC, labels DESC) AS r
  FROM chain)
SELECT s.kind AS session, ranked.labels AS chain
FROM ranked
JOIN sessions s ON s.id = ranked.session
WHERE ranked.r = 1 AND ranked.total_ms > 0
ORDER BY s.id;
