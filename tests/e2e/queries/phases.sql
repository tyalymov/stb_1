-- How many commands of each role ran, wrappers left out, as they enclose the others.
SELECT c.role, count(*) AS commands
FROM commands c
JOIN roles r ON r.name = c.role
WHERE c.role NOT IN ('build', 'cmakeBuild', 'cmakeInstall', 'ctest')
GROUP BY c.role
ORDER BY min(r.id);
