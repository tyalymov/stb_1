cmake_minimum_required(VERSION 4.3)
project(cxx_modules CXX)

# C++20 named modules: the library shapes exports the module shapes, which
# imports the module units from units.cppm; app imports shapes. CMake scans
# each source for the modules it provides and imports, then builds the
# module that a source imports before that source. Of the generators used
# here only Ninja and Ninja Multi-Config build modules; Makefiles cannot.
# Modules need Clang 17 or GCC 14 or newer. Nothing uses `import std`.

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

add_library(shapes STATIC)
target_sources(shapes PUBLIC FILE_SET CXX_MODULES FILES units.cppm shapes.cppm)

add_executable(app main.cpp)
target_link_libraries(app PRIVATE shapes)
