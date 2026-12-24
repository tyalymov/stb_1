cmake_minimum_required(VERSION 4.3)
project(failing_compile C)

# broken.c stops on #error, so the build fails on purpose. With one job
# both generators build the library good, compile main.c, then fail on
# broken.c, and app is never linked.

add_library(good STATIC good.c)

add_executable(app main.c broken.c)
target_link_libraries(app PRIVATE good)
