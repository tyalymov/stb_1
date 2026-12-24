cmake_minimum_required(VERSION 4.3)
project(interface C)

# app -> iface (INTERFACE) -> deep (STATIC), plus an imported library. The
# File API lists iface and ext apart from the built targets, and app's own
# "dependencies" jump over iface straight to deep.

add_library(deep STATIC deep.c)

add_library(iface INTERFACE)
target_link_libraries(iface INTERFACE deep)

add_library(ext STATIC IMPORTED)
set_target_properties(ext PROPERTIES IMPORTED_LOCATION ${CMAKE_CURRENT_SOURCE_DIR}/libext.a)

add_executable(app app.c)
target_link_libraries(app PRIVATE iface)
