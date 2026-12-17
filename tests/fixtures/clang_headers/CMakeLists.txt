cmake_minimum_required(VERSION 4.3)
project(clang_headers CXX)

# Three sources and two headers, built to show where Clang spends its time.
# heavy.hpp instantiates a deep chain of templates and costs milliseconds;
# light.hpp costs next to nothing. a.cpp includes both, b.cpp only heavy,
# c.cpp only light. No standard header is included, so a trace of any
# granularity stays small and its numbers do not depend on the C++ library.
#
# -ftime-trace is the project's own business: CMake attaches the trace of a
# compile (CMake 4.4 and newer) but never adds the flag. Granularity 0 keeps
# every include, however short.

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-ftime-trace -ftime-trace-granularity=0)
endif()

add_executable(app a.cpp b.cpp c.cpp)
target_include_directories(app PRIVATE include)
