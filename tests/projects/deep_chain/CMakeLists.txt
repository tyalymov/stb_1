cmake_minimum_required(VERSION 4.3)
project(deep_chain C)

# Eight static libraries in a line, l1 <- l2 <- ... <- l8, and a program on
# top of l8. Each library has one source, made from level.c.in at configure
# time, whose function calls the one of the level below. The generators
# build the objects of a target after every target it links, so the build
# runs the levels one after another.

set(previous "")
foreach(level RANGE 1 8)
    math(EXPR below "${level} - 1")
    configure_file(level.c.in l${level}.c @ONLY)
    add_library(l${level} STATIC ${CMAKE_CURRENT_BINARY_DIR}/l${level}.c)
    if(previous)
        target_link_libraries(l${level} PUBLIC ${previous})
    endif()
    set(previous l${level})
endforeach()

add_executable(app main.c)
target_link_libraries(app PRIVATE l8)
