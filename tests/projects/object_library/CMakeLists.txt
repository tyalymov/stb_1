cmake_minimum_required(VERSION 4.3)
project(object_library C)

# An OBJECT library compiled once and linked into two programs. The File API
# lists its objects among the sources of each program, and each link reads
# them from the library's own object directory.

add_library(common OBJECT util.c log.c)

add_executable(tool1 tool1.c)
target_link_libraries(tool1 PRIVATE common)

add_executable(tool2 tool2.c)
target_link_libraries(tool2 PRIVATE common)
