-- The generator of the build tree, whether the store held a build to report, and whether
-- the CMake version is known (never the value, as the runs cover several versions).
SELECT generator, build IS NOT NULL AS has_build, cmake_version IS NOT NULL AS has_cmake_version
FROM meta;
