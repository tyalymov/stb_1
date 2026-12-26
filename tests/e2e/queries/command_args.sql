-- The words of every command line in their order, joined by ' | ' to show where one
-- word ends: commands.sql has the line as CMake wrote it.
SELECT c.key,
       (SELECT group_concat(a.arg, ' | ' ORDER BY a.position)
        FROM command_args a WHERE a.command_id = c.id) AS args
FROM commands c
ORDER BY c.id;
