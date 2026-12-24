cmake_minimum_required(VERSION 4.3)
project(common_header CXX)

# Four sources of one program, and every one of them includes common.hpp.
# The header includes no standard header, so a Clang trace stays small and
# does not depend on the C++ library. Build with -ftime-trace to let
# `longpole analyze --plugins clang` see each source read the header.

add_executable(app main.cpp a.cpp b.cpp c.cpp)
target_include_directories(app PRIVATE include)
