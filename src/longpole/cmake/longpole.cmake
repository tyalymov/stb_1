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
#   LONGPOLE_STORE       capture store; a relative path is taken from the build
#                        directory, empty means .longpole there
#   LONGPOLE_LABELS      labels for every capture, a list ("sha:abc;ci:42")
#   LONGPOLE_PLUGINS     capture plugins, comma-separated masks (core.*)
#   LONGPOLE_EXECUTABLE  the longpole program (found on PATH)
#
# Only the top-level project records: a copy of the module included by a
# dependency (add_subdirectory, FetchContent) returns without a word, so a
# consumer who does not use longpole sees nothing and one who does is recorded
# once. A store, masks or labels value with a quote, a backslash or a tab or
# newline in it cannot go into the callback, so the module refuses it.
#
# The module cannot break the build: when it cannot record, it says why in one
# warning and registers nothing.

option(LONGPOLE "Record this build tree with longpole" ON)
set(LONGPOLE_STORE "" CACHE STRING "Store longpole writes captures to; relative to the build directory")
set(LONGPOLE_LABELS "" CACHE STRING "Labels for every capture, a list")
set(LONGPOLE_PLUGINS "core.*" CACHE STRING "Capture plugins, comma-separated glob masks")

function(_longpole_register)
  # The same number as MODULE_PROTOCOL in longpole; `longpole cmake-module --protocol` prints it.
  set(protocol 1)

  # A dependency's copy stays out of the way; PROJECT_IS_TOP_LEVEL is the including project's.
  # Two copies in one tree (a subdirectory without its own project()) register once.
  get_property(registered GLOBAL PROPERTY LONGPOLE_REGISTERED)
  if(NOT PROJECT_IS_TOP_LEVEL OR registered)
    return()
  endif()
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
  # find_program keeps a cached path forever, even after the program moved.
  if(LONGPOLE_EXECUTABLE AND NOT EXISTS "${LONGPOLE_EXECUTABLE}")
    unset(LONGPOLE_EXECUTABLE CACHE)
  endif()
  find_program(LONGPOLE_EXECUTABLE longpole DOC "The longpole program")
  if(NOT LONGPOLE_EXECUTABLE)
    message(WARNING "longpole: disabled: longpole not found; install it or set LONGPOLE_EXECUTABLE")
    return()
  endif()
  file(TO_CMAKE_PATH "${LONGPOLE_EXECUTABLE}" executable)

  if(LONGPOLE_STORE STREQUAL "")
    set(store .longpole)
  else()
    set(store "${LONGPOLE_STORE}")
  endif()
  file(TO_CMAKE_PATH "${store}" store)
  cmake_path(ABSOLUTE_PATH store BASE_DIRECTORY "${CMAKE_BINARY_DIR}" NORMALIZE)

  # CMake quotes an argument with a space in it; a quote inside one would end that early,
  # a backslash is dropped, and a tab or newline splits the argument.
  foreach(value IN ITEMS "${executable}" "${store}" "${LONGPOLE_PLUGINS}" ${LONGPOLE_LABELS})
    if(value MATCHES "[\"\\\\\t\r\n]")
      message(WARNING "longpole: disabled: ${value} has a quote, a backslash or a whitespace other than a space in it, which cannot go into the callback")
      return()
    endif()
  endforeach()

  # The probe also checks the masks, so a bad one is said once here, not at every hook.
  execute_process(
    COMMAND "${executable}" cmake-module --protocol "--plugins=${LONGPOLE_PLUGINS}"
    RESULT_VARIABLE result OUTPUT_VARIABLE answer ERROR_VARIABLE complaint
    OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_STRIP_TRAILING_WHITESPACE TIMEOUT 30)
  if(NOT result EQUAL 0 OR NOT answer MATCHES "^[0-9]+$")
    string(REGEX REPLACE "\n.*" "" complaint "${complaint}")
    message(WARNING "longpole: disabled: `${executable} cmake-module --protocol` failed (${result}): ${complaint}; a longpole older than this module needs an upgrade")
    return()
  endif()
  if(NOT answer EQUAL protocol)
    message(WARNING "longpole: disabled: ${executable} speaks module protocol ${answer}, this module ${protocol}; run `longpole cmake-module > ${CMAKE_CURRENT_FUNCTION_LIST_FILE}`")
    return()
  endif()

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

  # --label=VALUE, so a value that starts with a dash is still a value.
  set(callback "${executable}" capture --module-protocol ${protocol}
    --store "${store}" "--plugins=${LONGPOLE_PLUGINS}")
  foreach(label IN LISTS LONGPOLE_LABELS)
    if(NOT label STREQUAL "")
      list(APPEND callback "--label=${label}")
    endif()
  endforeach()

  set_property(GLOBAL PROPERTY LONGPOLE_REGISTERED TRUE)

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
