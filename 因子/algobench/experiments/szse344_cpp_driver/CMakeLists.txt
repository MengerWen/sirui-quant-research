cmake_minimum_required(VERSION 3.20)
project(szse344_cpp_driver LANGUAGES CXX)
include(../../cmake/SiruiBuildPolish.cmake)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
include(CTest)
find_package(Threads REQUIRED)
find_package(OpenSSL 3 REQUIRED COMPONENTS Crypto)

get_filename_component(REPO "${CMAKE_CURRENT_SOURCE_DIR}/../../../.." ABSOLUTE)
set(A3 "${REPO}/lv2_snapshot_workspace/native/sirui_guard")
set(TRACK_S "${CMAKE_CURRENT_SOURCE_DIR}/../szse344_cpp")
set(SIRUI_ARROW_ROOT "" CACHE PATH "Native Arrow and Parquet SDK")
if(SIRUI_ARROW_ROOT AND NOT DORIS_ARROW_SDK)
    set(DORIS_ARROW_SDK "${SIRUI_ARROW_ROOT}" CACHE PATH "Native Arrow SDK for A1")
endif()

function(add_foundations)
    set(BUILD_TESTING OFF)
    add_subdirectory("${REPO}/lv2_snapshot_workspace/native/doris_stream" doris)
    add_subdirectory("${REPO}/因子/algobench/native/object_publication" publication)
    add_subdirectory("${A3}" guard)
endfunction()
add_foundations()

add_library(szse344_driver_core STATIC packet.cpp process.cpp fast_probe.cpp priority_pool.cpp input_recovery.cpp)
target_include_directories(szse344_driver_core PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(szse344_driver_core PUBLIC sirui::doris_stream sirui_object_publication
    PRIVATE OpenSSL::Crypto Threads::Threads ${CMAKE_DL_LIBS})
add_executable(szse344_driver driver.cpp prepare.cpp "${A3}/contract.cpp" "${A3}/trading.cpp"
    "${A3}/../append_jsonl.cpp")
target_include_directories(szse344_driver PRIVATE "${A3}" "${CMAKE_CURRENT_BINARY_DIR}/guard")
target_link_libraries(szse344_driver PRIVATE szse344_driver_core OpenSSL::Crypto Threads::Threads)
add_dependencies(szse344_driver merge_factor_panels sirui_guard)
set(SCALES_SOURCE "${REPO}/因子/algobench/native/stock_structural_scales.cpp")
file(SHA256 "${SCALES_SOURCE}" SCALE_SOURCE_SHA)
file(SHA256 "${REPO}/third_party/nlohmann-json/json.hpp" SCALE_JSON_SHA)
add_executable(stock_structural_scales "${SCALES_SOURCE}")
target_compile_definitions(stock_structural_scales PRIVATE
    SCALE_SOURCE_HASH=${SCALE_SOURCE_SHA} SCALE_JSON_HASH=${SCALE_JSON_SHA})
add_dependencies(szse344_driver stock_structural_scales)
set(SCOPE "${REPO}/因子/algobench/configs/open5m_corrected_344_scope_v3.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${SCOPE}")
file(SHA256 "${SCOPE}" SCOPE_SHA)
target_compile_definitions(szse344_driver PRIVATE B2_FEATURE_SCOPE_SHA="${SCOPE_SHA}")
if(TARGET doris_stream_mysql)
    add_dependencies(szse344_driver doris_stream_mysql)
endif()
if(MSVC)
    target_compile_options(szse344_driver PRIVATE /utf-8 /W4 /bigobj /fp:strict)
    target_compile_options(szse344_driver_core PRIVATE /utf-8 /W4 /bigobj /fp:strict)
else()
    target_compile_options(szse344_driver PRIVATE -Wall -Wextra -Wpedantic -fno-fast-math -ffp-contract=off)
    target_compile_options(szse344_driver_core PRIVATE -Wall -Wextra -Wpedantic -fno-fast-math -ffp-contract=off)
endif()

if(BUILD_TESTING)
    if(UNIX)
        add_executable(szse344_synthetic_benchmark EXCLUDE_FROM_ALL tests/synthetic_benchmark.cpp)
        target_include_directories(szse344_synthetic_benchmark PRIVATE "${TRACK_S}")
        target_link_libraries(szse344_synthetic_benchmark PRIVATE szse344_driver_core Threads::Threads)
        target_compile_options(szse344_synthetic_benchmark PRIVATE -fno-fast-math -ffp-contract=off)
    endif()
    add_executable(szse344_protocol_fixture tests/probe_fixture.cpp "${TRACK_S}/page_stock_stream.cpp")
    target_include_directories(szse344_protocol_fixture PRIVATE "${TRACK_S}")
    target_link_libraries(szse344_protocol_fixture PRIVATE szse344_driver_core Threads::Threads)
    add_executable(szse344_readback_test tests/readback.cpp)
    target_link_libraries(szse344_readback_test PRIVATE szse344_driver_core)
    add_executable(szse344_priority_test tests/priority.cpp)
    target_link_libraries(szse344_priority_test PRIVATE szse344_driver_core Threads::Threads)
    add_executable(szse344_input_recovery_test tests/input_recovery.cpp)
    target_link_libraries(szse344_input_recovery_test PRIVATE szse344_driver_core)
    add_test(NAME szse344-priority-and-memory COMMAND szse344_priority_test)
    add_test(NAME szse344-input-recovery COMMAND szse344_input_recovery_test)
    set_tests_properties(szse344-priority-and-memory PROPERTIES TIMEOUT 30)
    set(B2_TEST_PATH "" CACHE STRING "PATH with only native DLLs, no Python executables")
    set(B2_REAL_PROBE "" CACHE FILEPATH "Optional frozen Track S probe for the same replay")
    set(B2_REAL_CORE "" CACHE FILEPATH "Optional frozen Track S page core for fast replay")
    set(B2_REAL_LIBRARY_DIRS "" CACHE STRING "Optional native ELF search paths for testing")
    set(B2_TEST_WORK "${CMAKE_CURRENT_BINARY_DIR}/offline" CACHE PATH "Root for temporary acceptance payloads")
    if(UNIX AND B2_REAL_CORE AND B2_REAL_PROBE)
        add_library(szse344_slow_test_core SHARED tests/slow_core.cpp)
        target_include_directories(szse344_slow_test_core PRIVATE "${TRACK_S}")
        target_link_libraries(szse344_slow_test_core PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
        set(B2_SLOW_TEST_CORE "$<TARGET_FILE:szse344_slow_test_core>")
    endif()
    add_test(NAME szse344-offline-chain COMMAND "${CMAKE_COMMAND}"
        "-DDRIVER=$<TARGET_FILE:szse344_driver>" "-DMERGER=$<TARGET_FILE:merge_factor_panels>"
        "-DDORIS=$<TARGET_FILE:doris-stream>"
        "-DPROBE=$<TARGET_FILE:szse344_protocol_fixture>" "-DGUARD=$<TARGET_FILE:sirui_guard>"
        "-DLAUNCHER=${CMAKE_CURRENT_SOURCE_DIR}/run_guarded_day.sh"
        "-DREADBACK=$<TARGET_FILE:szse344_readback_test>"
        "-DRECOVERY=$<TARGET_FILE:szse344_input_recovery_test>"
        "-DMANIFEST=${SCOPE}" "-DSCALES=$<TARGET_FILE:stock_structural_scales>"
        "-DFIXTURES=${CMAKE_CURRENT_SOURCE_DIR}/tests/frozen"
        "-DWORK=${B2_TEST_WORK}"
        "-DTEST_PATH=${B2_TEST_PATH}" "-DRUNTIME_DIRS=${B2_REAL_LIBRARY_DIRS}"
        "-DREAL_PROBE=${B2_REAL_PROBE}" "-DREAL_CORE=${B2_REAL_CORE}" "-DSLOW_CORE=${B2_SLOW_TEST_CORE}"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/offline.cmake")
    set_tests_properties(szse344-offline-chain PROPERTIES TIMEOUT 420)
endif()
