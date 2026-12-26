-- The source and build roots as a client joins paths to them: the spelling at position 0,
-- with symlinks resolved. The runner masks the real directories as <src> and <build>.
SELECT root, spelling
FROM root_spellings
WHERE position = 0
ORDER BY root;
