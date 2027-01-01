# longpole.cmake: record the configure, build, install and test runs of this build tree.
#
# Cache variables: LONGPOLE_ENABLE, LONGPOLE_STORE, LONGPOLE_LABELS, LONGPOLE_EXECUTABLE.
# The README of longpole, "Record a build", says how to include this file and what they mean:
# https://github.com/tyalymov/longpole#record-a-build

# PROJECT_IS_TOP_LEVEL is true in a dependency without its own project(), so compare directories.
if(NOT CMAKE_CURRENT_SOURCE_DIR STREQUAL CMAKE_SOURCE_DIR)
  return()
endif()

option(LONGPOLE_ENABLE "Record this build tree with longpole" ON)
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
  if(NOT LONGPOLE_ENABLE)
    message(STATUS "longpole: off (LONGPOLE_ENABLE is ${LONGPOLE_ENABLE})")
    return()
  endif()
  # An old CMake or no longpole is a status, not a warning: a project that keeps the module
  # is also built by people who do not use longpole.
  # 4.0 to 4.2 have the command, but only behind an experimental gate; calling it fails.
  if(CMAKE_VERSION VERSION_LESS 4.3)
    message(STATUS "longpole: disabled: CMake ${CMAKE_VERSION} is older than 4.3 and has no instrumentation API")
    return()
  endif()
  if(CMAKE_GENERATOR MATCHES "^(Visual Studio|Xcode)")
    message(WARNING "longpole: disabled: the ${CMAKE_GENERATOR} generator records no build steps; use Ninja or Makefiles")
    return()
  endif()
  # Only without a value: find_program makes a relative -D value absolute from the current directory.
  # OPTIONAL: CMAKE_FIND_REQUIRED (CMake 4.1) would make a missing program fatal before the message.
  if(NOT LONGPOLE_EXECUTABLE)
    find_program(LONGPOLE_EXECUTABLE longpole OPTIONAL DOC "The longpole program")
  endif()
  if(NOT LONGPOLE_EXECUTABLE)
    message(STATUS "longpole: disabled: longpole not found; install it or set LONGPOLE_EXECUTABLE")
    return()
  endif()
  # cmake_path(SET), since file(TO_CMAKE_PATH) reads a colon as a list separator. A relative
  # value is taken from the build directory, so the callback works from any directory.
  cmake_path(SET executable "${LONGPOLE_EXECUTABLE}")
  cmake_path(ABSOLUTE_PATH executable BASE_DIRECTORY "${CMAKE_BINARY_DIR}" NORMALIZE)
  # A value the user set was not searched for, so a typo or a directory gets here.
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

  # The data longpole stores; CMake fails the configure on an option it does not know.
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
