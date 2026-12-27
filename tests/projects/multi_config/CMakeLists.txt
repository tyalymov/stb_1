cmake_minimum_required(VERSION 4.3)
project(multi_config C)

# Meant for Ninja Multi-Config: one build tree holds Debug, Release and
# RelWithDebInfo, and `cmake --build --config Release` builds one of them.
# Each configuration puts its objects and programs in a directory of its
# own. app reports its configuration, so the configurations differ.

add_library(core STATIC core.c)

add_executable(app main.c)
target_link_libraries(app PRIVATE core)
target_compile_definitions(app PRIVATE "BUILD_CONFIG=\"$<CONFIG>\"")

enable_testing()
add_test(NAME app COMMAND app)
