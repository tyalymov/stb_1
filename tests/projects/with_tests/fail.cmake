# Sleeps, then fails. A failing test that took no time would tie with the
# test before it on the critical path, and a millisecond of rounding would
# decide which of the two ends the chain.
execute_process(COMMAND ${CMAKE_COMMAND} -E sleep 0.3)
message(FATAL_ERROR "fails on purpose")
