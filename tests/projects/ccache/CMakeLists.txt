cmake_minimum_required(VERSION 4.3)
project(ccache C)

# Three sources of one program. Build it through ccache, for example with
# -DCMAKE_C_COMPILER_LAUNCHER=ccache, then clean and build again: the
# second build takes its objects from the cache.

add_executable(app main.c a.c b.c)
