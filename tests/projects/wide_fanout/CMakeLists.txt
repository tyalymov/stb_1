cmake_minimum_required(VERSION 4.3)
project(wide_fanout C)

# Eight static libraries that know nothing of each other, all linked into
# one program. Each library has one source, made from leaf.c.in at
# configure time. With enough jobs the eight compiles overlap, and only the
# link of app has to wait for all of them.

set(leaves "")
foreach(leaf RANGE 1 8)
    configure_file(leaf.c.in w${leaf}.c @ONLY)
    add_library(w${leaf} STATIC ${CMAKE_CURRENT_BINARY_DIR}/w${leaf}.c)
    list(APPEND leaves w${leaf})
endforeach()

add_executable(app main.c)
target_link_libraries(app PRIVATE ${leaves})
