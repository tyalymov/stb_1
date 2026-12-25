cmake_minimum_required(VERSION 4.3)
project(unity C)

# A unity build: CMake writes unity_0_c.c and unity_1_c.c into the build
# tree, two sources each, and compiles those instead of the four sources.
# main.c stays out of the batches and compiles on its own.

add_executable(app main.c a.c b.c c.c d.c)
set_target_properties(app PROPERTIES UNITY_BUILD ON UNITY_BUILD_BATCH_SIZE 2)
set_source_files_properties(main.c PROPERTIES SKIP_UNITY_BUILD_INCLUSION ON)
