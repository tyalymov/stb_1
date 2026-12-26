-- The source and build roots, as the paths of the report are relative to them.
SELECT root, spelling
FROM root_spellings
WHERE position = 0
ORDER BY root;
