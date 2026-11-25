cmake_minimum_required(VERSION 3.20)
find_package(LibArchive REQUIRED)
get_filename_component(repo "${CMAKE_CURRENT_SOURCE_DIR}/../../../.." ABSOLUTE)
set(guard "${repo}/lv2_snapshot_workspace/native/sirui_guard")
set(scope "${repo}/因子/algobench/configs/sse_public_340_scope_v3.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${scope}")
file(SHA256 "${scope}" scope_bytes_sha)

function(add_day_foundations)
    set(BUILD_TESTING OFF)
    if(SIRUI_ARROW_ROOT AND NOT DORIS_ARROW_SDK)
        set(DORIS_ARROW_SDK "${SIRUI_ARROW_ROOT}" CACHE PATH "Native Arrow SDK for the SSE driver")
    endif()
    add_subdirectory("${repo}/lv2_snapshot_workspace/native/doris_stream" doris)
    add_subdirectory("${repo}/因子/algobench/native/object_publication" publication)
    add_subdirectory("${guard}" guard)
endfunction()
add_day_foundations()
set_property(SOURCE page_core.cpp APPEND PROPERTY COMPILE_OPTIONS -Wpedantic)

if(SIRUI_ARROW_ROOT)
    find_library(sse_parquet NAMES parquet PATHS "${SIRUI_ARROW_ROOT}" "${SIRUI_ARROW_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
else()
    find_package(Parquet CONFIG REQUIRED)
    set(sse_parquet Parquet::parquet_shared)
endif()

set(clock_sources
    "${CMAKE_CURRENT_SOURCE_DIR}/stage4a_clock.cpp"
    "${repo}/因子/algobench/native/sse_clock_support.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS ${clock_sources})
set(clock_identity "")
foreach(clock_source IN LISTS clock_sources)
    file(SHA256 "${clock_source}" clock_hash)
    string(APPEND clock_identity "${clock_hash}")
endforeach()
string(SHA256 clock_identity "${clock_identity}")

add_library(sse340_driver_core STATIC driver_clock.cpp driver_packet.cpp driver_process.cpp
    stage4a_clock.cpp stage4a_pipeline.cpp sse_priority_pool.cpp)
target_compile_definitions(sse340_driver_core PRIVATE SSE340_STAGE4A_CLOCK_SHA="${clock_identity}")
target_link_libraries(sse340_driver_core PUBLIC sirui::doris_stream sirui_object_publication sse340_page_core
    "${sse_parquet}" LibArchive::LibArchive Threads::Threads)
target_compile_options(sse340_driver_core PRIVATE -Wall -Wextra -Wpedantic -fno-fast-math -ffp-contract=off)
add_executable(sse340_driver driver.cpp "${guard}/contract.cpp" "${guard}/trading.cpp" "${guard}/../append_jsonl.cpp")
target_include_directories(sse340_driver PRIVATE "${guard}" "${CMAKE_CURRENT_BINARY_DIR}/guard")
target_compile_definitions(sse340_driver PRIVATE SSE340_SCOPE_BYTES_SHA="${scope_bytes_sha}")
target_link_libraries(sse340_driver PRIVATE sse340_driver_core "${OPENBLAS_LIBRARY}" ${CMAKE_DL_LIBS})
target_compile_options(sse340_driver PRIVATE -Wall -Wextra -Wpedantic -fno-fast-math -ffp-contract=off)
add_dependencies(sse340_driver sse340_page_probe merge_factor_panels sirui_guard)
if(TARGET doris_stream_mysql)
    add_dependencies(sse340_driver doris_stream_mysql)
endif()

if(SSE340_BUILD_CONTRACT_FIXTURE)
    add_executable(sse340_stage3_check stage3_check.cpp)
    target_link_libraries(sse340_stage3_check PRIVATE sse340_driver_core)
    foreach(stage3_test stream offline)
        add_test(NAME sse340_stage3_${stage3_test}
            COMMAND "${CMAKE_COMMAND}" "-Dtest=${stage3_test}" "-Dbuild=${CMAKE_CURRENT_BINARY_DIR}"
            "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Ddriver=$<TARGET_FILE:sse340_driver>"
            "-Dcore=$<TARGET_FILE:sse340_page_core>" "-Dcheck=$<TARGET_FILE:sse340_stage3_check>"
            "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>" "-Dmerger=$<TARGET_FILE:merge_factor_panels>"
            "-Druntime=${sse_runtime}" "-Dscope=${scope}" "-Dreference=${CMAKE_CURRENT_SOURCE_DIR}/stage2d_expected.json"
            "-Dlauncher=${CMAKE_CURRENT_SOURCE_DIR}/run_guarded_day.sh"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/stage3_contract.cmake")
        set_tests_properties(sse340_stage3_${stage3_test} PROPERTIES TIMEOUT 240)
    endforeach()

    add_executable(sse340_stage4a_check stage4a_check.cpp)
    target_link_libraries(sse340_stage4a_check PRIVATE sse340_driver_core)
    add_test(NAME sse340_stage4a_pipeline
        COMMAND "${CMAKE_COMMAND}" "-Dbuild=${CMAKE_CURRENT_BINARY_DIR}"
        "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Ddriver=$<TARGET_FILE:sse340_driver>"
        "-Dcore=$<TARGET_FILE:sse340_page_core>" "-Dstage3=$<TARGET_FILE:sse340_stage3_check>"
        "-Dcheck=$<TARGET_FILE:sse340_stage4a_check>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
        "-Dmerger=$<TARGET_FILE:merge_factor_panels>" "-Druntime=${sse_runtime}" "-Dscope=${scope}"
        "-Dreference=${CMAKE_CURRENT_SOURCE_DIR}/stage2d_expected.json"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/stage4a_contract.cmake")
    set_tests_properties(sse340_stage4a_pipeline PROPERTIES TIMEOUT 240)

    add_executable(sse340_e2_driver_priority tests/sse_e2_driver_priority.cpp)
    target_link_libraries(sse340_e2_driver_priority PRIVATE sse340_driver_core)
    add_test(NAME sse340_e2_driver_priority COMMAND "$<TARGET_FILE:sse340_e2_driver_priority>")
    set_tests_properties(sse340_e2_driver_priority PROPERTIES TIMEOUT 30)

    add_executable(sse340_e2_driver_check tests/sse_e2_driver_check.cpp
        "${repo}/因子/algobench/native/object_publication/tests/mock_s3.cpp")
    target_link_libraries(sse340_e2_driver_check PRIVATE sse340_driver_core)
    add_test(NAME sse340_e2_driver_end_to_end COMMAND "${CMAKE_COMMAND}"
        "-Dbuild=${CMAKE_CURRENT_BINARY_DIR}" "-Dprobe=$<TARGET_FILE:sse340_page_probe>"
        "-Ddriver=$<TARGET_FILE:sse340_driver>" "-Dcore=$<TARGET_FILE:sse340_page_core>"
        "-Dstage3=$<TARGET_FILE:sse340_stage3_check>" "-Dstage4a=$<TARGET_FILE:sse340_stage4a_check>"
        "-Dcheck=$<TARGET_FILE:sse340_e2_driver_check>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
        "-Dmerger=$<TARGET_FILE:merge_factor_panels>" "-Druntime=${sse_runtime}" "-Dscope=${scope}"
        "-Dreference=${CMAKE_CURRENT_SOURCE_DIR}/stage2d_expected.json"
        "-Dlauncher=${CMAKE_CURRENT_SOURCE_DIR}/run_guarded_day.sh"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/sse_e2_driver_contract.cmake")
    set_tests_properties(sse340_e2_driver_end_to_end PROPERTIES TIMEOUT 240)
endif()
