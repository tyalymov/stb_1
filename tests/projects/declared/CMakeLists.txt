cmake_minimum_required(VERSION 3.20)
project(declared NONE)

# The query is declared in the project, not written into the build tree.
# -DNO_QUERY=ON reconfigures the same tree without the calls.
if(NOT NO_QUERY)
    cmake_instrumentation(
        API_VERSION 1
        DATA_VERSION 1
        HOOKS postGenerate postCMakeBuild
        CALLBACK ${CALLBACK})
    cmake_file_api(QUERY API_VERSION 1 CODEMODEL 2)
endif()

add_custom_command(
    OUTPUT out.txt
    COMMAND ${CMAKE_COMMAND} -E touch out.txt
    DEPENDS in.txt
)
add_custom_target(all_steps ALL DEPENDS out.txt)
