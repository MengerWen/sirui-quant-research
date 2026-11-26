cmake_minimum_required(VERSION 3.19)
project(szse_calibration_cpp LANGUAGES CXX)
include(../../cmake/SiruiBuildPolish.cmake)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(BUILD_TESTING OFF CACHE BOOL "Build tests in the shared dependencies")

set(native "${CMAKE_CURRENT_SOURCE_DIR}/..")
set(repo "${native}/../../..")
set(opening "${native}/../experiments/szse344_cpp")
set(SCIPY_LSAP_SOURCE "" CACHE PATH "SciPy 1.18.0 rectangular LSAP source directory")
set(SVML_SOURCE "" CACHE PATH "NumPy 2.4.6 SVML source directory")

function(require_sha file expected)
    if(NOT EXISTS "${file}")
        message(FATAL_ERROR "Missing frozen dependency: ${file}")
    endif()
    file(SHA256 "${file}" observed)
    if(NOT observed STREQUAL expected)
        message(FATAL_ERROR "Frozen dependency SHA-256 differs: ${file}")
    endif()
endfunction()

require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp" 73d78155990732311a116bc04f7f64d874c0f3793172e9aab12a476cb3d15c2c)
require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.h" 12127316115bb13a2927e84f532d09428a86a5cbf8f41e9773f0c3e0e1293197)

set(svml "${SVML_SOURCE}/linux/avx512")
require_sha("${svml}/svml_z0_exp_d_ha.s" fd6538e25d5f689e34e35b136d3bda0d09b78142e468e15e6b895a889f5b0b60)
require_sha("${svml}/svml_z0_exp2_d_ha.s" c7bee9116061694cc7b85ff6071333b3e36c9e25c6eb64ca9c6b54cbe2902022)
require_sha("${svml}/svml_z0_log_d_ha.s" 24708becd6d7676ddc33c4030ed8a3bed86f82614a4eaf017f74017b3a3cc995)
require_sha("${svml}/svml_z0_pow_d_ha.s" 24282a2d15f708249486a519a47e11a8d2696c14c6437115b0613e21cbf71e01)
require_sha("${svml}/svml_z0_expm1_d_ha.s" fbe1d10456ca98fd600203802c6eda843baf1d488bccb51378f8eb96399f06f3)
enable_language(ASM)

add_subdirectory("${repo}/lv2_snapshot_workspace/native/doris_stream" doris-stream EXCLUDE_FROM_ALL)
add_subdirectory("${native}/object_publication" object-publication EXCLUDE_FROM_ALL)
add_subdirectory("${repo}/lv2_snapshot_workspace/native/sirui_guard" sirui-guard EXCLUDE_FROM_ALL)
find_package(Threads REQUIRED)
find_package(OpenSSL 3.0 REQUIRED COMPONENTS Crypto)

add_library(szse_calibration_core STATIC
    normalization.cpp observations.cpp depth_support.cpp reductions.cpp stream_reductions.cpp f40.cpp runtime.cpp calibration.cpp
    "${native}/calibration_stock_support.cpp"
    "${native}/calibration_assignment.cpp" "${native}/pair_svml_math.cpp"
    "${opening}/opening_replay.cpp" "${opening}/opening_f40.cpp" "${opening}/opening_f40_matching.cpp"
    "${opening}/opening_response_templates.cpp"
    "${opening}/opening_depth.cpp" "${opening}/opening_cancel_lifecycle.cpp"
    "${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp"
    "${svml}/svml_z0_exp_d_ha.s" "${svml}/svml_z0_exp2_d_ha.s"
    "${svml}/svml_z0_log_d_ha.s" "${svml}/svml_z0_pow_d_ha.s" "${svml}/svml_z0_expm1_d_ha.s")
target_include_directories(szse_calibration_core PUBLIC "${opening}" PRIVATE "${native}")
target_include_directories(szse_calibration_core SYSTEM PRIVATE "${SCIPY_LSAP_SOURCE}")
target_compile_definitions(szse_calibration_core PRIVATE
    SZSE344_DEPTH_SVML SZSE344_F40_MATCHING SZSE344_OPENING_CANDIDATES)
target_compile_options(szse_calibration_core PRIVATE
    $<$<COMPILE_LANGUAGE:CXX>:-fno-fast-math;-ffp-contract=off>)
target_link_libraries(szse_calibration_core PUBLIC sirui::doris_stream sirui_object_publication PRIVATE Threads::Threads OpenSSL::Crypto)

option(SZSE_CALIBRATION_TRACK_S "Build the shared page core with all five Track S production definitions" OFF)
if(SZSE_CALIBRATION_TRACK_S)
    set(POCKETFFT_SOURCE "" CACHE PATH "NumPy 2.4.6 PocketFFT source directory")
    set(OPENBLAS_LIBRARY "" CACHE FILEPATH "NumPy 2.4.6 ILP64 OpenBLAS shared library")
    require_sha("${POCKETFFT_SOURCE}/pocketfft_hdronly.h" 50f4ddbe60432325f560c706b6f1c49f9e0949fc7f20ae6499f2299e37d9790c)
    require_sha("${OPENBLAS_LIBRARY}" 05c9f9eb89ee68a4b9d673184fa91c99587e736392c0c2d49180a8aa5303d080)
    target_compile_definitions(szse_calibration_core PRIVATE SZSE344_NATIVE_SCORING SZSE344_OPENING_PHASE)
    target_sources(szse_calibration_core PRIVATE "${opening}/opening_cancel_phase.cpp" "${opening}/opening_window_states.cpp")
    target_include_directories(szse_calibration_core SYSTEM PRIVATE "${POCKETFFT_SOURCE}")
    target_link_libraries(szse_calibration_core PRIVATE "${OPENBLAS_LIBRARY}")
endif()

add_executable(szse-calibration main.cpp)
target_link_libraries(szse-calibration PRIVATE szse_calibration_core)

if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_executable(szse_calibration_legacy_interval EXCLUDE_FROM_ALL "${native}/calibrate_szse_interval.cpp")
endif()

option(SZSE_CALIBRATION_TESTS "Run the frozen two-day production-contract fixture" OFF)
if(SZSE_CALIBRATION_TESTS)
    enable_testing()
    add_executable(szse_calibration_reference_test reference_test.cpp)
    target_link_libraries(szse_calibration_reference_test PRIVATE szse_calibration_core)
    add_dependencies(szse_calibration_reference_test sirui_guard)
    add_test(NAME szse_calibration_offline
        COMMAND "${CMAKE_COMMAND}"
            "-DCLI=$<TARGET_FILE:szse-calibration>"
            "-DREFERENCE_TEST=$<TARGET_FILE:szse_calibration_reference_test>"
            "-DGUARD=$<TARGET_FILE:sirui_guard>"
            "-DSOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
            "-DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/offline_test.cmake")
    set_tests_properties(szse_calibration_offline PROPERTIES TIMEOUT 60)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        add_executable(szse_calibration_performance_test performance_test.cpp)
        target_compile_definitions(szse_calibration_performance_test PRIVATE SZSE344_OPENING_CANDIDATES)
        target_compile_options(szse_calibration_performance_test PRIVATE -fno-fast-math -ffp-contract=off)
        target_link_libraries(szse_calibration_performance_test PRIVATE szse_calibration_core Threads::Threads)
        add_test(NAME szse_calibration_performance COMMAND szse_calibration_performance_test)
        set_tests_properties(szse_calibration_performance PROPERTIES TIMEOUT 120)
        add_executable(szse_calibration_fetch_test fetch_test.cpp)
        target_compile_options(szse_calibration_fetch_test PRIVATE -fno-fast-math -ffp-contract=off)
        target_link_libraries(szse_calibration_fetch_test PRIVATE szse_calibration_core Threads::Threads)
        add_test(NAME szse_calibration_fetch_abba COMMAND szse_calibration_fetch_test)
        set_tests_properties(szse_calibration_fetch_abba PROPERTIES TIMEOUT 120)
    endif()
endif()
