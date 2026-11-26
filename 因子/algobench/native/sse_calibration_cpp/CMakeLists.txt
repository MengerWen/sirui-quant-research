cmake_minimum_required(VERSION 3.19)
project(sse_calibration_cpp LANGUAGES CXX)
include(../../cmake/SiruiBuildPolish.cmake)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(BUILD_TESTING OFF CACHE BOOL "Enable shared dependency tests")

set(native "${CMAKE_CURRENT_SOURCE_DIR}/..")
set(repo "${native}/../../..")
set(opening "${native}/../experiments/sse340_cpp")

add_executable(stock_structural_scales "${native}/stock_structural_scales.cpp")
if(MSVC)
    target_compile_options(stock_structural_scales PRIVATE /utf-8 /fp:strict)
endif()
option(SSE_CALIBRATION_RESOLVER_ONLY "Build only the portable stock resolver" OFF)
if(SSE_CALIBRATION_RESOLVER_ONLY)
    return()
endif()
option(SSE_CALIBRATION_TESTS "Enable offline calibration regression" OFF)
if(SSE_CALIBRATION_TESTS)
    set(SSE340_BUILD_CONTRACT_FIXTURE ON)
endif()

find_package(Threads REQUIRED)
find_package(OpenSSL REQUIRED COMPONENTS Crypto)
add_subdirectory("${repo}/lv2_snapshot_workspace/native/doris_stream" doris-stream EXCLUDE_FROM_ALL)
add_subdirectory("${native}/object_publication" object-publication EXCLUDE_FROM_ALL)
add_subdirectory("${repo}/lv2_snapshot_workspace/native/sirui_guard" sirui-guard EXCLUDE_FROM_ALL)
# This also verifies the frozen math source and OpenBLAS identities.
add_subdirectory("${opening}" sse340 EXCLUDE_FROM_ALL)
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU" AND CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 15)
    # GCC 15 newly marks u8path deprecated in C++20. Keep diagnostics visible
    # while the shared factor source still uses it under its own -Werror policy.
    target_compile_options(sse340_page_core PRIVATE $<$<COMPILE_LANGUAGE:CXX>:-Wno-error=deprecated-declarations>)
    target_compile_options(sse340_page_probe PRIVATE $<$<COMPILE_LANGUAGE:CXX>:-Wno-error=deprecated-declarations>)
endif()

add_library(sse_calibration_core STATIC
    inputs.cpp observations.cpp book_support.cpp f40.cpp runtime.cpp calibration.cpp daily_support.cpp
    "${native}/szse_calibration_cpp/reductions.cpp"
    "${native}/calibration_stock_support.cpp" "${native}/calibration_merge_support.cpp"
    "${native}/calibration_assignment.cpp")
target_include_directories(sse_calibration_core PUBLIC "${opening}" "${native}/../experiments/szse344_cpp")
target_include_directories(sse_calibration_core SYSTEM PRIVATE
    "${POCKETFFT_SOURCE}" "${SCIPY_LSAP_SOURCE}" "${repo}/third_party/nlohmann-json")
target_compile_definitions(sse_calibration_core PRIVATE
    SSE340_STAGE2C SZSE344_DEPTH_SVML SZSE344_OPENING_PHASE SZSE344_OPENING_CANDIDATES)
target_compile_options(sse_calibration_core PRIVATE -Wall -Wextra -fno-fast-math -ffp-contract=off)
target_link_libraries(sse_calibration_core PUBLIC
    sirui::doris_stream sirui_object_publication sse340_page_core
    PRIVATE OpenSSL::Crypto Threads::Threads)
# The shared reductions only require types from the Shenzhen headers.
set_property(SOURCE "${native}/szse_calibration_cpp/reductions.cpp" PROPERTY INCLUDE_DIRECTORIES
    "${native}/../experiments/szse344_cpp")

add_executable(sse-calibration main.cpp)
target_link_libraries(sse-calibration PRIVATE sse_calibration_core)
if(TARGET doris_stream_mysql)
    add_dependencies(sse-calibration doris_stream_mysql)
endif()

if(SSE_CALIBRATION_TESTS)
    enable_testing()
    add_executable(sse_calibration_fixture fixture.cpp)
    target_link_libraries(sse_calibration_fixture PRIVATE sse_calibration_core)
    add_executable(sse_calibration_reference_test reference_test.cpp)
    target_link_libraries(sse_calibration_reference_test PRIVATE sse_calibration_core)
    add_executable(sse_calibration_consumer_test consumer_test.cpp)
    target_link_libraries(sse_calibration_consumer_test PRIVATE sse_calibration_core OpenSSL::Crypto)
    add_dependencies(sse_calibration_reference_test sse_calibration_consumer_test
        sse340_page_probe sse340_contract_fixture sse340_response_performance_test
        sse340_stage2c_matching_check sse340_stage2d_contract_check sirui_guard)
    if(SSE340_STAGE4B_BASELINE_LIBRARY)
        add_dependencies(sse_calibration_reference_test sse340_stage4b_extreme_check)
    endif()
    add_executable(sse_calibration_performance_test performance_test.cpp)
    target_compile_options(sse_calibration_performance_test PRIVATE -Wall -Wextra -fno-fast-math -ffp-contract=off)
    target_link_libraries(sse_calibration_performance_test PRIVATE sse_calibration_core)
    add_test(NAME sse_calibration_performance COMMAND sse_calibration_performance_test)
    set_tests_properties(sse_calibration_performance PROPERTIES TIMEOUT 120)
    add_executable(sse_calibration_heavy_stock_test heavy_stock_test.cpp)
    target_compile_options(sse_calibration_heavy_stock_test PRIVATE -Wall -Wextra -fno-fast-math -ffp-contract=off)
    target_link_libraries(sse_calibration_heavy_stock_test PRIVATE sse_calibration_core)
    add_test(NAME sse_calibration_heavy_stock COMMAND sse_calibration_heavy_stock_test)
    set_tests_properties(sse_calibration_heavy_stock PROPERTIES TIMEOUT 120)
    add_test(NAME sse_calibration_graph_admission COMMAND sse_calibration_heavy_stock_test --graph-abba 1 16)
    set_tests_properties(sse_calibration_graph_admission PROPERTIES TIMEOUT 120)
    add_executable(sse_calibration_fetch_test fetch_test.cpp)
    target_compile_options(sse_calibration_fetch_test PRIVATE -Wall -Wextra -fno-fast-math -ffp-contract=off)
    target_link_libraries(sse_calibration_fetch_test PRIVATE sirui::doris_stream Threads::Threads)
    target_include_directories(sse_calibration_fetch_test PRIVATE "${opening}")
    add_test(NAME sse_calibration_fetch COMMAND sse_calibration_fetch_test)
    set_tests_properties(sse_calibration_fetch PROPERTIES TIMEOUT 120)
    add_executable(native_assignment_boundary_check "../../tests/native_assignment_boundary_check.cpp")
    target_compile_options(native_assignment_boundary_check PRIVATE -Wall -Wextra -fno-fast-math -ffp-contract=off)
    target_link_libraries(native_assignment_boundary_check PRIVATE Threads::Threads)
    add_test(NAME native_assignment_boundary_check COMMAND native_assignment_boundary_check)
    add_test(NAME sse_calibration_offline
        COMMAND "${CMAKE_COMMAND}"
            "-DCLI=$<TARGET_FILE:sse-calibration>"
            "-DFIXTURE=$<TARGET_FILE:sse_calibration_fixture>"
            "-DREFERENCE=$<TARGET_FILE:sse_calibration_reference_test>"
            "-DRESOLVER=$<TARGET_FILE:stock_structural_scales>"
            "-DGUARD=$<TARGET_FILE:sirui_guard>"
            "-DPROBE=$<TARGET_FILE:sse340_page_probe>"
            "-DPAGE_FIXTURE=$<TARGET_FILE:sse340_contract_fixture>"
            "-DCONSUMER=$<TARGET_FILE:sse_calibration_consumer_test>"
            "-DFIXTURES=${CMAKE_CURRENT_SOURCE_DIR}/fixtures"
            "-DWORK=${CMAKE_CURRENT_BINARY_DIR}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/offline_test.cmake")
    set_tests_properties(sse_calibration_offline PROPERTIES TIMEOUT 120)
endif()
