cmake_minimum_required(VERSION 3.15)
project(sirui_guard LANGUAGES CXX)

set(CALENDAR "${CMAKE_CURRENT_SOURCE_DIR}/../../src/trading_holidays.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CALENDAR}")
file(READ "${CALENDAR}" GUARD_CALENDAR)
set(GUARD_SOURCE_REVISION "" CACHE STRING "Full source commit when Git is unavailable")
set(GUARD_REVISION "${GUARD_SOURCE_REVISION}")
if(NOT GUARD_REVISION)
    execute_process(COMMAND git rev-parse HEAD
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
        OUTPUT_VARIABLE GUARD_REVISION OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
endif()
if(GUARD_REVISION)
    string(LENGTH "${GUARD_REVISION}" GUARD_REVISION_LENGTH)
    if(NOT GUARD_REVISION MATCHES "^[0-9a-f]+$" OR
       NOT (GUARD_REVISION_LENGTH EQUAL 40 OR GUARD_REVISION_LENGTH EQUAL 64))
        message(FATAL_ERROR "GUARD_SOURCE_REVISION must be a full Git commit ID")
    endif()
else()
    set(GUARD_REVISION unknown)
endif()
configure_file(build_data.hpp.in build_data.hpp @ONLY)

add_executable(sirui_guard main.cpp contract.cpp trading.cpp ../append_jsonl.cpp)
target_include_directories(sirui_guard PRIVATE "${CMAKE_CURRENT_BINARY_DIR}")
set_target_properties(sirui_guard PROPERTIES CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON
    CXX_EXTENSIONS OFF)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    find_package(Threads REQUIRED)
    target_sources(sirui_guard PRIVATE linux.cpp linux_process.cpp linux_trading.cpp resources.cpp)
    target_link_libraries(sirui_guard PRIVATE Threads::Threads)
endif()
if(MSVC)
    target_compile_options(sirui_guard PRIVATE /W4 /utf-8 /permissive-)
elseif(MINGW)
    target_link_options(sirui_guard PRIVATE -municode)
endif()
if(NOT MSVC)
    target_compile_options(sirui_guard PRIVATE -Wall -Wextra -Wpedantic)
endif()
install(TARGETS sirui_guard RUNTIME DESTINATION bin)

include(CTest)
if(BUILD_TESTING)
    target_sources(sirui_guard PRIVATE self_test.cpp)
    target_compile_definitions(sirui_guard PRIVATE SIRUI_GUARD_TESTS)
    set(GUARD_TEST_TEMP "TMPDIR=${CMAKE_CURRENT_BINARY_DIR}"
        "TMP=${CMAKE_CURRENT_BINARY_DIR}" "TEMP=${CMAKE_CURRENT_BINARY_DIR}")
    add_test(NAME native-contract COMMAND "${CMAKE_COMMAND}" -E env "PATH="
        ${GUARD_TEST_TEMP} $<TARGET_FILE:sirui_guard> self-test)
    set_tests_properties(native-contract PROPERTIES TIMEOUT 30)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        option(GUARD_SYSTEMD_TEST "Test real scopes in a disposable Linux systemd user slice" OFF)
        if(GUARD_SYSTEMD_TEST)
            add_test(NAME systemd-contract COMMAND "${CMAKE_COMMAND}" -E env
                ${GUARD_TEST_TEMP} $<TARGET_FILE:sirui_guard> systemd-test)
            set_tests_properties(systemd-contract PROPERTIES TIMEOUT 120)
        endif()
    endif()
    set(GUARD_ORACLE_PYTHON "" CACHE FILEPATH "Python executable for frozen-reference comparison only")
    if(GUARD_ORACLE_PYTHON)
        add_test(NAME frozen-python-contract COMMAND "${CMAKE_COMMAND}" -E env
            ${GUARD_TEST_TEMP} "${CMAKE_COMMAND}"
            "-DORACLE_PYTHON=${GUARD_ORACLE_PYTHON}" "-DGUARD=$<TARGET_FILE:sirui_guard>"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/oracle.cmake")
        set_tests_properties(frozen-python-contract PROPERTIES TIMEOUT 60)
    endif()
endif()
