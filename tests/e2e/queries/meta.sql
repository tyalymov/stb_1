-- The generator of the build tree, and whether the store held a build to report.
SELECT generator, build IS NOT NULL AS has_build
FROM meta;
