cmake_minimum_required(VERSION 3.20)
project(szse344_track_s LANGUAGES CXX ASM)
include(../../cmake/SiruiBuildPolish.cmake)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
find_package(OpenSSL 3 REQUIRED COMPONENTS Crypto)
find_package(Threads REQUIRED)

set(ARROW_INCLUDE "" CACHE PATH "Arrow C++ headers")
set(ARROW_LIBRARY "" CACHE FILEPATH "Arrow C++ shared library")
set(POCKETFFT_SOURCE "" CACHE PATH "Frozen PocketFFT sources")
set(SVML_SOURCE "" CACHE PATH "Frozen NumPy SVML sources")
set(OPENBLAS_LIBRARY "" CACHE FILEPATH "Frozen ILP64 OpenBLAS shared library")
set(SCIPY_LSAP_SOURCE "" CACHE PATH "Frozen SciPy rectangular LSAP sources")

function(require_sha path expected)
    if(NOT EXISTS "${path}")
        message(FATAL_ERROR "Missing frozen dependency: ${path}")
    endif()
    file(SHA256 "${path}" observed)
    if(NOT observed STREQUAL expected)
        message(FATAL_ERROR "Frozen dependency SHA-256 differs: ${path}")
    endif()
endfunction()

if(NOT EXISTS "${ARROW_INCLUDE}/arrow/api.h" OR NOT EXISTS "${ARROW_LIBRARY}")
    message(FATAL_ERROR "Set ARROW_INCLUDE and ARROW_LIBRARY to your Arrow C++ SDK")
endif()
require_sha("${POCKETFFT_SOURCE}/pocketfft_hdronly.h" 50f4ddbe60432325f560c706b6f1c49f9e0949fc7f20ae6499f2299e37d9790c)
require_sha("${OPENBLAS_LIBRARY}" 05c9f9eb89ee68a4b9d673184fa91c99587e736392c0c2d49180a8aa5303d080)
require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp" 73d78155990732311a116bc04f7f64d874c0f3793172e9aab12a476cb3d15c2c)
require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.h" 12127316115bb13a2927e84f532d09428a86a5cbf8f41e9773f0c3e0e1293197)
set(svml "${SVML_SOURCE}/linux/avx512")
require_sha("${svml}/svml_z0_exp_d_ha.s" fd6538e25d5f689e34e35b136d3bda0d09b78142e468e15e6b895a889f5b0b60)
require_sha("${svml}/svml_z0_exp2_d_ha.s" c7bee9116061694cc7b85ff6071333b3e36c9e25c6eb64ca9c6b54cbe2902022)
require_sha("${svml}/svml_z0_expm1_d_ha.s" fbe1d10456ca98fd600203802c6eda843baf1d488bccb51378f8eb96399f06f3)
require_sha("${svml}/svml_z0_log_d_ha.s" 24708becd6d7676ddc33c4030ed8a3bed86f82614a4eaf017f74017b3a3cc995)
require_sha("${svml}/svml_z0_pow_d_ha.s" 24282a2d15f708249486a519a47e11a8d2696c14c6437115b0613e21cbf71e01)

add_library(szse344_page_core SHARED
    page_core.cpp opening_replay.cpp opening_f40.cpp opening_depth.cpp opening_cancel_lifecycle.cpp
    native_rule_probes.cpp native_rule_probe_page.cpp
    opening_candidates.cpp opening_chains.cpp opening_aggressive.cpp opening_impacts.cpp opening_response_templates.cpp
    opening_f40_matching.cpp opening_scored_orders.cpp opening_attribution.cpp opening_cancel_phase.cpp opening_window_states.cpp
    "${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp"
    "${svml}/svml_z0_exp_d_ha.s" "${svml}/svml_z0_exp2_d_ha.s" "${svml}/svml_z0_expm1_d_ha.s"
    "${svml}/svml_z0_log_d_ha.s" "${svml}/svml_z0_pow_d_ha.s")
target_compile_definitions(szse344_page_core PRIVATE SZSE344_NATIVE_SCORING SZSE344_OPENING_PHASE
    SZSE344_DEPTH_SVML SZSE344_F40_MATCHING SZSE344_OPENING_CANDIDATES SZSE344_NATIVE_RULE_PROBES)
target_include_directories(szse344_page_core SYSTEM PRIVATE "${ARROW_INCLUDE}" "${SCIPY_LSAP_SOURCE}" "${POCKETFFT_SOURCE}")
target_link_libraries(szse344_page_core PRIVATE "${ARROW_LIBRARY}" "${OPENBLAS_LIBRARY}" OpenSSL::Crypto Threads::Threads)
target_link_options(szse344_page_core PRIVATE -Wl,-z,defs)

add_executable(szse344_page_probe page_cli.cpp page_stock_stream.cpp)
target_link_libraries(szse344_page_probe PRIVATE szse344_page_core Threads::Threads)
set_target_properties(szse344_page_probe PROPERTIES BUILD_RPATH_USE_ORIGIN ON INSTALL_RPATH "$ORIGIN")

foreach(target szse344_page_core szse344_page_probe)
    target_compile_options(${target} PRIVATE "$<$<COMPILE_LANGUAGE:CXX>:-Wall;-Wextra;-fno-fast-math;-ffp-contract=off>")
endforeach()

include(CTest)
if(BUILD_TESTING)
    set(SZSE344_BASELINE_PROBE "" CACHE FILEPATH "Pre-change page probe for the optional 344-column bit comparison")
    if(SZSE344_BASELINE_PROBE)
        set(baseline_probe_argument "${SZSE344_BASELINE_PROBE}")
    endif()
    add_executable(szse344_production_fast_check tests/s3a_production_fast_check.cpp)
    target_include_directories(szse344_production_fast_check PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
    target_include_directories(szse344_production_fast_check SYSTEM PRIVATE "${ARROW_INCLUDE}")
    target_compile_options(szse344_production_fast_check PRIVATE -fno-fast-math -ffp-contract=off)
    target_link_libraries(szse344_production_fast_check PRIVATE szse344_page_core "${ARROW_LIBRARY}" Threads::Threads)
    add_test(NAME szse344-production-fast COMMAND szse344_production_fast_check
        $<TARGET_FILE:szse344_page_probe> ${baseline_probe_argument})
    add_executable(szse344_native_rule_probes_check tests/native_rule_probes_check.cpp)
    target_include_directories(szse344_native_rule_probes_check PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(szse344_native_rule_probes_check PRIVATE szse344_page_core Threads::Threads)
    add_test(NAME szse344-native-rule-probes COMMAND szse344_native_rule_probes_check)
endif()
