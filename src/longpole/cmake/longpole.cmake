# longpole.cmake: record the configure, build, install and test runs of this
# build tree with longpole, which finds the long pole of a CMake build.
#
# Written by `longpole cmake-module > cmake/longpole.cmake`. Keep the copy in
# the repository and write it again the same way after upgrading longpole.
# In the top-level CMakeLists.txt, after project():
#
#   list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
#   include(longpole OPTIONAL)
#
# Cache variables; a project sets its defaults with set(... CACHE ...) before
# the include, a build overrides them with -D:
#
#   LONGPOLE             record this tree (ON)
#   LONGPOLE_STORE       capture store (${CMAKE_BINARY_DIR}/.longpole)
#   LONGPOLE_LABELS      labels for every capture, a list ("sha:abc;ci:42")
#   LONGPOLE_PLUGINS     capture plugins, comma-separated masks (core.*)
#   LONGPOLE_EXECUTABLE  the longpole program (found on PATH)
#
# The module cannot break the build: when it cannot record, it says why in one
# warning and registers nothing.

include_guard(GLOBAL)

option(LONGPOLE "Record this build tree with longpole" ON)
set(LONGPOLE_STORE "${CMAKE_BINARY_DIR}/.longpole" CACHE PATH "Store longpole writes captures to")
set(LONGPOLE_LABELS "" CACHE STRING "Labels for every capture, a list")
set(LONGPOLE_PLUGINS "core.*" CACHE STRING "Capture plugins, comma-separated glob masks")

function(_longpole_register)
  # The same number as MODULE_PROTOCOL in longpole; `longpole cmake-module --protocol` prints it.
  set(protocol 1)

  if(NOT LONGPOLE)
    message(STATUS "longpole: off (LONGPOLE is ${LONGPOLE})")
    return()
  endif()
  # 4.0 to 4.2 have the command, but only behind an experimental gate; calling it fails.
  if(CMAKE_VERSION VERSION_LESS 4.3)
    message(WARNING "longpole: disabled: CMake ${CMAKE_VERSION} is older than 4.3 and has no instrumentation API")
    return()
  endif()
  if(CMAKE_GENERATOR MATCHES "^(Visual Studio|Xcode)")
    message(WARNING "longpole: disabled: the ${CMAKE_GENERATOR} generator records no build steps; use Ninja or Makefiles")
    return()
  endif()
  if(EXISTS "${CMAKE_BINARY_DIR}/.cmake/instrumentation/v1/query/longpole.json")
    message(STATUS "longpole: 'longpole enable' records this tree already")
    return()
  endif()
  find_program(LONGPOLE_EXECUTABLE longpole DOC "The longpole program")
  if(NOT LONGPOLE_EXECUTABLE OR NOT EXISTS "${LONGPOLE_EXECUTABLE}")
    message(WARNING "longpole: disabled: longpole not found (LONGPOLE_EXECUTABLE is ${LONGPOLE_EXECUTABLE}); install it or set LONGPOLE_EXECUTABLE")
    return()
  endif()
  execute_process(
    COMMAND "${LONGPOLE_EXECUTABLE}" cmake-module --protocol
    RESULT_VARIABLE result OUTPUT_VARIABLE answer ERROR_QUIET OUTPUT_STRIP_TRAILING_WHITESPACE)
  if(NOT result EQUAL 0 OR NOT answer MATCHES "^[0-9]+$")
    message(WARNING "longpole: disabled: ${LONGPOLE_EXECUTABLE} is too old for this module; upgrade longpole")
    return()
  endif()
  if(NOT answer EQUAL protocol)
    message(WARNING "longpole: disabled: ${LONGPOLE_EXECUTABLE} speaks module protocol ${answer}, this module ${protocol}; run `longpole cmake-module > ${CMAKE_CURRENT_FUNCTION_LIST_FILE}`")
    return()
  endif()
  cmake_path(ABSOLUTE_PATH LONGPOLE_STORE BASE_DIRECTORY "${CMAKE_BINARY_DIR}" NORMALIZE OUTPUT_VARIABLE store)
  # CMake quotes an argument with a space in it; a quote inside one would end that early.
  foreach(value IN ITEMS "${store}" "${LONGPOLE_PLUGINS}" ${LONGPOLE_LABELS})
    if(value MATCHES "\"")
      message(WARNING "longpole: disabled: ${value} has a quote in it, which cannot go into the callback")
      return()
    endif()
  endforeach()

  # The options enable asks for; CMake fails the configure on one it does not know.
  set(data_version 1.0)
  set(options staticSystemInformation dynamicSystemInformation trace)
  if(CMAKE_VERSION VERSION_GREATER_EQUAL 4.4)
    set(data_version 1.1)
    list(APPEND options captureOutput compileTrace)
  endif()
  if(CMAKE_VERSION VERSION_GREATER_EQUAL 4.5)
    set(data_version 1.2)
    list(APPEND options processMetrics)
  endif()

  set(callback "${LONGPOLE_EXECUTABLE}" capture --module-protocol ${protocol}
    --store "${store}" "--plugins=${LONGPOLE_PLUGINS}")
  foreach(label IN LISTS LONGPOLE_LABELS)
    list(APPEND callback --label "${label}")
  endforeach()

  cmake_instrumentation(
    API_VERSION 1
    DATA_VERSION ${data_version}
    HOOKS postGenerate postCMakeBuild postCMakeInstall postCMakeWorkflow postCTest
    OPTIONS ${options}
    CALLBACK ${callback})
  cmake_file_api(QUERY API_VERSION 1 CODEMODEL 2 TOOLCHAINS 1)
  message(STATUS "longpole: recording into ${store}")
endfunction()

_longpole_register()
