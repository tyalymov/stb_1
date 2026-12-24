cmake_minimum_required(VERSION 4.3)
project(fanout C)

# One executable from eight independent generated sources. Generator i
# sleeps (i + 1) / 10 s, from 0.1 to 0.8 s, and depends on nothing else, so
# with enough jobs the eight steps overlap and the build takes about the
# longest sleep instead of their sum. The sleeps differ so that a list of
# them sorted by time has one order. This is the test project for measuring
# parallelism and utilization.

set(generate ${CMAKE_CURRENT_SOURCE_DIR}/generate.cmake)
set(parts "")
foreach(i RANGE 0 7)
    set(output ${CMAKE_CURRENT_BINARY_DIR}/part${i}.c)
    math(EXPR tenths "${i} + 1")
    file(WRITE ${CMAKE_CURRENT_BINARY_DIR}/part${i}.c.in "int part${i}(void) { return ${i}; }\n")
    add_custom_command(
        OUTPUT ${output}
        COMMAND ${CMAKE_COMMAND} -DSLEEP=0.${tenths} -DINPUT=${CMAKE_CURRENT_BINARY_DIR}/part${i}.c.in
                -DOUTPUT=${output} -P ${generate}
        DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/part${i}.c.in ${generate}
        COMMENT "generating part${i}.c (sleep 0.${tenths})"
    )
    list(APPEND parts ${output})
endforeach()

add_executable(fanout main.c ${parts})
