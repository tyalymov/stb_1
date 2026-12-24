cmake_minimum_required(VERSION 4.3)
project(codegen C)

# A header made by a custom command, owned by a custom target that only lists
# it in DEPENDS. uses_hdr includes the header and is ordered after the target
# with add_dependencies. The File API gives the custom target no source for
# hdr.h; it lists hdr.h.rule instead.

add_custom_command(
    OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/hdr.h
    COMMAND ${CMAKE_COMMAND} -E sleep 0.3
    COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/hdr.h.in ${CMAKE_CURRENT_BINARY_DIR}/hdr.h
    DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/hdr.h.in
    COMMENT "making hdr.h"
)
add_custom_target(headers DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/hdr.h)

add_executable(uses_hdr main.c)
target_include_directories(uses_hdr PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
add_dependencies(uses_hdr headers)
