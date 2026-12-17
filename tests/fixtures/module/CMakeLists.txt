cmake_minimum_required(VERSION 3.20)
project(module NONE)

# The project as a user writes it: the module is a copy in cmake/, written by
# `longpole cmake-module`, and one line includes it. Nothing to compile, so the
# tests do not depend on a compiler; a custom command gives the build a step.
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(longpole OPTIONAL)

add_custom_command(
    OUTPUT out.txt
    COMMAND ${CMAKE_COMMAND} -E touch out.txt
    DEPENDS in.txt
)
add_custom_target(all_steps ALL DEPENDS out.txt)
