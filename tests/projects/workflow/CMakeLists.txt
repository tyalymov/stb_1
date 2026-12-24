cmake_minimum_required(VERSION 4.3)
project(workflow C)

# The smallest project that exercises every step of `cmake --workflow`:
# one executable, one test, one install rule. CMakePresets.json defines the
# presets the workflow runs.

add_executable(hello hello.c)
enable_testing()
add_test(NAME hello_runs COMMAND hello)
install(TARGETS hello RUNTIME DESTINATION bin)
# Copying one file takes under a millisecond, and CMake records whole
# milliseconds. An install recorded as 0 ms has no critical path, and one
# that takes 1 ms under load has one, so the install sleeps to always have it.
install(CODE "execute_process(COMMAND \"${CMAKE_COMMAND}\" -E sleep 0.3)")
