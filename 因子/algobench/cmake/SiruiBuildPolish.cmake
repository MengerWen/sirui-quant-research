# Apply once per build tree branch. A parent project's flags are inherited by
# its add_subdirectory() dependencies, which can also be configured standalone.
include_guard(DIRECTORY)

option(SIRUI_BUILD_POLISH "Enable the GNU/Linux build policy" ON)
option(SIRUI_BUILD_POLISH_LTO "Enable GNU LTO and local symbol binding" OFF)
set(SIRUI_BUILD_POLISH_ISA "generic" CACHE STRING "x86-64 tuning: generic, tune-native, v3 or native")
set_property(CACHE SIRUI_BUILD_POLISH_ISA PROPERTY STRINGS generic tune-native v3 native)
set(SIRUI_BUILD_POLISH_LTO_JOBS "auto" CACHE STRING "GNU LTO worker limit (auto or a positive integer)")
set(SIRUI_BUILD_POLISH_PGO "off" CACHE STRING "GNU PGO phase: off, generate or use")
set_property(CACHE SIRUI_BUILD_POLISH_PGO PROPERTY STRINGS off generate use)
set(SIRUI_BUILD_POLISH_PROFILE_DIR "" CACHE PATH "GCC profile data for this build tree")

if(NOT SIRUI_BUILD_POLISH OR NOT CMAKE_SYSTEM_NAME STREQUAL "Linux"
        OR NOT CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    return()
endif()

set(_sirui_cxx_options -fno-fast-math -ffp-contract=off)
set(_sirui_link_options ${_sirui_cxx_options})

if(CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|amd64|AMD64)$")
    if(SIRUI_BUILD_POLISH_ISA STREQUAL "generic")
        list(APPEND _sirui_cxx_options -march=x86-64 -mtune=generic)
    elseif(SIRUI_BUILD_POLISH_ISA STREQUAL "tune-native")
        list(APPEND _sirui_cxx_options -march=x86-64 -mtune=native)
    elseif(SIRUI_BUILD_POLISH_ISA STREQUAL "v3")
        list(APPEND _sirui_cxx_options -march=x86-64-v3 -mtune=generic)
    elseif(SIRUI_BUILD_POLISH_ISA STREQUAL "native")
        list(APPEND _sirui_cxx_options -march=native -mtune=native)
    else()
        message(FATAL_ERROR "Unknown SIRUI_BUILD_POLISH_ISA=${SIRUI_BUILD_POLISH_ISA}")
    endif()
elseif(NOT SIRUI_BUILD_POLISH_ISA STREQUAL "generic")
    message(FATAL_ERROR "SIRUI_BUILD_POLISH_ISA=${SIRUI_BUILD_POLISH_ISA} requires x86-64")
endif()

if(SIRUI_BUILD_POLISH_LTO)
    if(NOT SIRUI_BUILD_POLISH_LTO_JOBS MATCHES "^(auto|[1-9][0-9]*)$")
        message(FATAL_ERROR "SIRUI_BUILD_POLISH_LTO_JOBS must be auto or a positive integer")
    endif()
    list(APPEND _sirui_cxx_options "-flto=${SIRUI_BUILD_POLISH_LTO_JOBS}" -fno-semantic-interposition)
    # LTO can optimize at link time. Preserve the same FP and ISA policy there.
    set(_sirui_link_options ${_sirui_cxx_options})

    # ar's auto-discovered plugin can belong to the host GCC when CXX comes
    # from a separate toolchain. Index archives with this compiler's plugin.
    execute_process(COMMAND "${CMAKE_CXX_COMPILER}" -print-prog-name=lto-wrapper
        OUTPUT_VARIABLE _sirui_lto_wrapper OUTPUT_STRIP_TRAILING_WHITESPACE
        RESULT_VARIABLE _sirui_lto_status)
    get_filename_component(_sirui_lto_dir "${_sirui_lto_wrapper}" DIRECTORY)
    set(_sirui_lto_plugin "${_sirui_lto_dir}/liblto_plugin.so")
    if(NOT _sirui_lto_status EQUAL 0 OR NOT IS_ABSOLUTE "${_sirui_lto_wrapper}" OR NOT EXISTS "${_sirui_lto_plugin}")
        message(FATAL_ERROR "Cannot locate the LTO plugin for ${CMAKE_CXX_COMPILER}")
    endif()
    set(CMAKE_CXX_ARCHIVE_CREATE "<CMAKE_AR> --plugin=\"${_sirui_lto_plugin}\" qc <TARGET> <LINK_FLAGS> <OBJECTS>")
    set(CMAKE_CXX_ARCHIVE_APPEND "<CMAKE_AR> --plugin=\"${_sirui_lto_plugin}\" q <TARGET> <LINK_FLAGS> <OBJECTS>")
    set(CMAKE_CXX_ARCHIVE_FINISH "<CMAKE_RANLIB> --plugin=\"${_sirui_lto_plugin}\" <TARGET>")
    unset(_sirui_lto_plugin)
    unset(_sirui_lto_dir)
    unset(_sirui_lto_wrapper)
    unset(_sirui_lto_status)
endif()

if(NOT SIRUI_BUILD_POLISH_PGO STREQUAL "off")
    if(NOT IS_ABSOLUTE "${SIRUI_BUILD_POLISH_PROFILE_DIR}")
        message(FATAL_ERROR "PGO requires an absolute SIRUI_BUILD_POLISH_PROFILE_DIR")
    endif()
    if(SIRUI_BUILD_POLISH_PGO STREQUAL "generate")
        set(_sirui_profile "-fprofile-generate=${SIRUI_BUILD_POLISH_PROFILE_DIR}")
        list(APPEND _sirui_cxx_options -fprofile-update=atomic)
    elseif(SIRUI_BUILD_POLISH_PGO STREQUAL "use")
        file(GLOB_RECURSE _sirui_gcda LIST_DIRECTORIES FALSE "${SIRUI_BUILD_POLISH_PROFILE_DIR}/*.gcda")
        if(NOT _sirui_gcda)
            message(FATAL_ERROR "No trained GCC profiles in ${SIRUI_BUILD_POLISH_PROFILE_DIR}")
        endif()
        unset(_sirui_gcda)
        set(_sirui_profile "-fprofile-use=${SIRUI_BUILD_POLISH_PROFILE_DIR}")
        # Test-only and online-only translation units can be absent from offline training.
        # Keep missing-profile warnings and fail on incompatible counters or CFGs.
        list(APPEND _sirui_cxx_options -fprofile-correction -fprofile-partial-training
            -Wno-error=missing-profile -Werror=coverage-mismatch)
    else()
        message(FATAL_ERROR "Unknown SIRUI_BUILD_POLISH_PGO=${SIRUI_BUILD_POLISH_PGO}")
    endif()
    list(APPEND _sirui_cxx_options "${_sirui_profile}" "-fprofile-prefix-path=${CMAKE_BINARY_DIR}")
    list(APPEND _sirui_link_options "${_sirui_profile}")
    unset(_sirui_profile)
endif()

add_compile_options("$<$<COMPILE_LANGUAGE:CXX>:${_sirui_cxx_options}>")
add_link_options(${_sirui_link_options})
unset(_sirui_cxx_options)
unset(_sirui_link_options)
