cmake_minimum_required(VERSION 4.3)
project(pch CXX)

# app precompiles pch.hpp and tool reuses app's precompiled header, so
# every compile of both targets waits for that one compile. CMake writes
# cmake_pch.hxx, which includes pch.hpp, and builds cmake_pch.hxx.gch with
# GCC or cmake_pch.hxx.pch with Clang.

add_executable(app main.cpp a.cpp)
target_precompile_headers(app PRIVATE pch.hpp)

add_executable(tool tool.cpp)
target_precompile_headers(tool REUSE_FROM app)
