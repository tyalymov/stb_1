# longpole.cmake: record the configure, build, install and test runs of this
# build tree with longpole, which finds the long pole of a CMake build.
#
# Copy this file into the project as cmake/longpole.cmake and keep the copy in
# the repository. Its protocol must match the one of the installed longpole:
# after an upgrade that changes it, `longpole capture` refuses the callback at
# each hook and records nothing, so copy the file of the installed longpole
# again. In the top-level CMakeLists.txt, after project():
#
#   include("${CMAKE_CURRENT_SOURCE_DIR}/cmake/longpole.cmake" OPTIONAL)
#
# Cache variables; a project sets its defaults with set(... CACHE ...) before
# the include, a build overrides them with -D:
#
#   LONGPOLE             record this tree (ON)
#   LONGPOLE_STORE       the store (.longpole in the build directory); a relative
#                        path is taken from the build directory
#   LONGPOLE_LABELS      labels for everything recorded, a list ("sha:abc;ci:42")
#   LONGPOLE_EXECUTABLE  the longpole program (found on PATH); a relative path is
#                        taken from the build directory
#
# Only the top-level directory records: a copy of the module included from
# another directory (a dependency by add_subdirectory or FetchContent) returns
# before it declares anything, so a consumer who does not use longpole sees
# nothing and one who does is recorded once. A longpole path, store or label
# with a quote, a backslash, a semicolon or a tab or newline in it cannot go
# into the callback, so the module refuses it.
#
# The module cannot break the build: when it cannot record, it says why in one
# warning and registers nothing.

# PROJECT_IS_TOP_LEVEL is true in a dependency without its own project(), so compare directories.
if(NOT CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_SOURCE_DIR)
  return()
endif()

option(LONGPOLE "Record this build tree with longpole" ON)
set(LONGPOLE_STORE "${CMAKE_BINARY_DIR}/.longpole" CACHE STRING "Store longpole writes to; relative to the build directory")
set(LONGPOLE_LABELS "" CACHE STRING "Labels for everything recorded, a list")

function(_longpole_register)
  # The same number as MODULE_PROTOCOL in longpole; capture refuses a callback of another one.
  set(protocol 1)

  # The module included twice at the top level registers once.
  get_property(registered GLOBAL PROPERTY LONGPOLE_REGISTERED)
  if(registered)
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
  # OPTIONAL: CMAKE_FIND_REQUIRED (CMake 4.1) would make a missing program fatal before the warning.
  find_program(LONGPOLE_EXECUTABLE longpole OPTIONAL DOC "The longpole program")
  if(NOT LONGPOLE_EXECUTABLE)
    message(WARNING "longpole: disabled: longpole not found; install it or set LONGPOLE_EXECUTABLE")
    return()
  endif()
  # cmake_path(SET), since file(TO_CMAKE_PATH) reads a colon as a list separator. A relative
  # value is taken from the build directory, so the callback works from any directory.
  cmake_path(SET executable "${LONGPOLE_EXECUTABLE}")
  cmake_path(ABSOLUTE_PATH executable BASE_DIRECTORY "${CMAKE_BINARY_DIR}" NORMALIZE)
  # find_program trusts a value that is already set, so a typo or a directory gets here.
  if(IS_DIRECTORY "${executable}" OR NOT IS_EXECUTABLE "${executable}")
    message(WARNING "longpole: disabled: ${executable} is not an executable file; fix LONGPOLE_EXECUTABLE")
    return()
  endif()

  cmake_path(SET store "${LONGPOLE_STORE}")
  cmake_path(ABSOLUTE_PATH store BASE_DIRECTORY "${CMAKE_BINARY_DIR}" NORMALIZE)

  # CMake quotes an argument with a space in it; a quote inside one would end that early,
  # a backslash is dropped, and a tab or newline splits the argument. The callback is a
  # list, so a semicolon splits it too (labels are a list already and never hold one).
  foreach(value IN ITEMS "${executable}" "${store}" ${LONGPOLE_LABELS})
    if(value MATCHES "[;\"\\\\\t\r\n]")
      message(WARNING "longpole: disabled: ${value} has a quote, a backslash, a semicolon or a whitespace other than a space in it, which cannot go into the callback")
      return()
    endif()
  endforeach()

  # Every option this CMake accepts; CMake fails the configure on one it does not know.
  set(data_version 1.0)
  set(options staticSystemInformation dynamicSystemInformation)
  if(CMAKE_VERSION VERSION_GREATER_EQUAL 4.4)
    set(data_version 1.1)
    list(APPEND options captureOutput compileTrace)
  endif()
  if(CMAKE_VERSION VERSION_GREATER_EQUAL 4.5)
    set(data_version 1.2)
    list(APPEND options processMetrics)
  endif()

  # --label=VALUE, so a value that starts with a dash is still a value. The store comes last:
  # CMake appends the index after it.
  set(callback "${executable}" capture --module-protocol ${protocol})
  foreach(label IN LISTS LONGPOLE_LABELS)
    if(NOT label STREQUAL "")
      list(APPEND callback "--label=${label}")
    endif()
  endforeach()
  list(APPEND callback "${store}")

  set_property(GLOBAL PROPERTY LONGPOLE_REGISTERED TRUE)

  cmake_instrumentation(
    API_VERSION 1
    DATA_VERSION ${data_version}
    HOOKS postGenerate postCMakeBuild postCMakeInstall postCTest
    OPTIONS ${options}
    CALLBACK ${callback})
  cmake_file_api(QUERY API_VERSION 1 CODEMODEL 2)
  message(STATUS "longpole: recording into ${store}")
endfunction()

_longpole_register()
