cmake_minimum_required(VERSION 3.17)
project(n04_engine LANGUAGES CXX)

set(N04_ARROW_ROOT "" CACHE PATH "Prefix with Arrow/Parquet headers and C++ libraries")
if(N04_ARROW_ROOT)
    find_library(N04_ARROW arrow PATHS "${N04_ARROW_ROOT}" "${N04_ARROW_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
    find_library(N04_PARQUET parquet PATHS "${N04_ARROW_ROOT}" "${N04_ARROW_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
    add_library(n04_arrow INTERFACE)
    target_include_directories(n04_arrow SYSTEM INTERFACE "${N04_ARROW_ROOT}/include")
    target_link_libraries(n04_arrow INTERFACE "${N04_PARQUET}" "${N04_ARROW}")
else()
    find_package(Arrow CONFIG REQUIRED)
    find_package(Parquet CONFIG REQUIRED)
    add_library(n04_arrow INTERFACE)
    target_link_libraries(n04_arrow INTERFACE Parquet::parquet_shared Arrow::arrow_shared)
endif()
find_package(OpenSSL REQUIRED COMPONENTS Crypto)
find_package(Threads REQUIRED)
find_path(N04_JSON_INCLUDE_DIR NAMES json.hpp PATH_SUFFIXES nlohmann nlohmann-json
    HINTS "${CMAKE_CURRENT_SOURCE_DIR}/../../../../third_party/nlohmann-json" REQUIRED)

add_library(n04_parquet STATIC parquet.cpp)
target_compile_features(n04_parquet PUBLIC cxx_std_20)
target_link_libraries(n04_parquet PUBLIC n04_arrow OpenSSL::Crypto)
target_include_directories(n04_parquet PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_include_directories(n04_parquet SYSTEM PUBLIC "${N04_JSON_INCLUDE_DIR}")
add_library(n04_six_axis STATIC config.cpp market.cpp matcher.cpp calibrator.cpp optimizer.cpp portfolio.cpp simulate.cpp)
target_link_libraries(n04_six_axis PUBLIC n04_parquet PRIVATE Threads::Threads)
add_executable(n04_engine main.cpp replay.cpp audit.cpp audit_v2.cpp)
target_link_libraries(n04_engine PRIVATE n04_six_axis)
if(MSVC)
    target_compile_options(n04_parquet PUBLIC /W4 /fp:strict /utf-8)
    target_compile_definitions(n04_parquet PUBLIC NOMINMAX)
else()
    target_compile_options(n04_parquet PUBLIC -Wall -Wextra -Wpedantic -ffp-contract=off)
endif()

include(CTest)
if(BUILD_TESTING)
    add_executable(n04_fixture tests/fixture.cpp)
    target_link_libraries(n04_fixture PRIVATE n04_parquet)
    add_test(NAME n04_offline
        COMMAND "${CMAKE_COMMAND}"
            "-DENGINE=$<TARGET_FILE:n04_engine>"
            "-DFIXTURE=$<TARGET_FILE:n04_fixture>"
            "-DWORK=${CMAKE_CURRENT_BINARY_DIR}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/offline.cmake")
    add_executable(n04_six_axis_fixture tests/test_six_axis.cpp)
    target_link_libraries(n04_six_axis_fixture PRIVATE n04_six_axis)
    add_test(NAME n04_six_axis_matcher COMMAND n04_six_axis_fixture matcher)
    add_test(NAME n04_sweep_depth COMMAND n04_six_axis_fixture sweep-depth)
    foreach(test IN ITEMS m1m2 pit large_shard)
        add_test(NAME n04_six_axis_${test}
            COMMAND "${CMAKE_COMMAND}"
                "-DENGINE=$<TARGET_FILE:n04_engine>"
                "-DFIXTURE=$<TARGET_FILE:n04_six_axis_fixture>"
                "-DWORK=${CMAKE_CURRENT_BINARY_DIR}"
                "-DCASE=${test}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/six_axis.cmake")
    endforeach()
    add_executable(n04_m3m4_fixture tests/test_m3m4.cpp)
    target_link_libraries(n04_m3m4_fixture PRIVATE n04_six_axis)
    add_test(NAME n04_calibrator COMMAND n04_m3m4_fixture calibration)
    add_test(NAME n04_residual_allocator COMMAND n04_m3m4_fixture optimizer)
    add_test(NAME n04_execution_config COMMAND n04_m3m4_fixture execution-config)
    foreach(test IN ITEMS portfolio cross_day_pit verify_v2 execution_limits liquidity_base)
        add_test(NAME n04_six_axis_${test}
            COMMAND "${CMAKE_COMMAND}"
                "-DENGINE=$<TARGET_FILE:n04_engine>"
                "-DFIXTURE=$<TARGET_FILE:n04_m3m4_fixture>"
                "-DBASE_FIXTURE=$<TARGET_FILE:n04_six_axis_fixture>"
                "-DWORK=${CMAKE_CURRENT_BINARY_DIR}"
                "-DCASE=${test}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/m3m4.cmake")
    endforeach()
endif()
