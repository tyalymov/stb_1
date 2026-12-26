-- Each session in the order it ran: its commands, those of them that failed (wrappers
-- such as cmakeBuild left out, as they fail with their children), and its labels.
SELECT s.kind,
       (SELECT count(*) FROM commands c WHERE c.session_id = s.id) AS commands,
       (SELECT count(*) FROM commands c
        WHERE c.session_id = s.id AND c.result <> 0
          AND c.role NOT IN ('build', 'cmakeBuild', 'cmakeInstall', 'ctest')) AS failed,
       (SELECT group_concat(l.label, ' ' ORDER BY l.position)
        FROM session_labels l WHERE l.session_id = s.id) AS labels
FROM sessions s
ORDER BY s.id;
