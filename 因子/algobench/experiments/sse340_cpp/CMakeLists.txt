cmake_minimum_required(VERSION 3.16)
project(sse340_page LANGUAGES CXX)
include(../../cmake/SiruiBuildPolish.cmake)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(ARROW_INCLUDE "" CACHE PATH "Arrow C++ headers")
set(ARROW_LIBRARY "" CACHE FILEPATH "Arrow C++ shared library or Windows import library")
set(POCKETFFT_SOURCE "" CACHE PATH "NumPy 2.4.6 PocketFFT source directory")
set(SVML_SOURCE "" CACHE PATH "NumPy 2.4.6 SVML source directory")
set(OPENBLAS_LIBRARY "" CACHE FILEPATH "NumPy 2.4.6 ILP64 OpenBLAS shared library")
set(SCIPY_LSAP_SOURCE "" CACHE PATH "SciPy 1.18.0 rectangular LSAP source directory")
option(SSE340_WINDOWS_CONTRACT_ONLY "Build the Windows fixture runner with local CRT math" OFF)
option(SSE340_BUILD_CONTRACT_FIXTURE "Build the SHPAGES1 fixture writer and enable the contract regression" OFF)
option(SSE340_BUILD_DRIVER "Build the GNU/Linux SSE day driver and shared foundations" OFF)

function(require_sha path expected)
    if(NOT EXISTS "${path}")
        message(FATAL_ERROR "Missing frozen dependency: ${path}")
    endif()
    file(SHA256 "${path}" actual)
    if(NOT actual STREQUAL expected)
        message(FATAL_ERROR "Frozen dependency SHA-256 differs: ${path}")
    endif()
endfunction()

if(NOT EXISTS "${ARROW_INCLUDE}/arrow/api.h" OR NOT EXISTS "${ARROW_LIBRARY}")
    message(FATAL_ERROR "Set ARROW_INCLUDE and ARROW_LIBRARY to your Arrow C++ SDK")
endif()

if(SSE340_BUILD_CONTRACT_FIXTURE)
    add_executable(sse340_contract_fixture contract_fixture.cpp)
    target_include_directories(sse340_contract_fixture SYSTEM PRIVATE "${ARROW_INCLUDE}")
    target_link_libraries(sse340_contract_fixture PRIVATE "${ARROW_LIBRARY}")
endif()
require_sha("${POCKETFFT_SOURCE}/pocketfft_hdronly.h" 50f4ddbe60432325f560c706b6f1c49f9e0949fc7f20ae6499f2299e37d9790c)
require_sha("${POCKETFFT_SOURCE}/LICENSE.md" a85ca13fdf90160b64a0698215868c13b74d835ad0a4e2ba44713b8c5058a056)

set(native "${CMAKE_CURRENT_SOURCE_DIR}/../../native")
set(json "${CMAKE_CURRENT_SOURCE_DIR}/../../../../third_party/nlohmann-json")
add_library(sse340_page_core SHARED page_core.cpp sse_page_envelope.cpp sse_clock_map.cpp sse_opening_replay.cpp stage2_native_probes.cpp
    sse_opening_depth.cpp opening_cancel_phase.cpp
    opening_impacts.cpp opening_window_states.cpp opening_cancel_lifecycle.cpp opening_aggressive.cpp
    opening_candidates.cpp opening_chains.cpp opening_response_templates.cpp
    "${native}/sse_clock_support.cpp" "${native}/sse_event_order.cpp"
    "${native}/sse_order_ledger.cpp" "${native}/sse_public_levels.cpp"
    "${native}/active_revision_ring.cpp"
    "${native}/opening_cpp/opening_cancel_phase.cpp")
target_include_directories(sse340_page_core SYSTEM PRIVATE "${ARROW_INCLUDE}" "${POCKETFFT_SOURCE}" "${json}" "${SCIPY_LSAP_SOURCE}")
target_compile_definitions(sse340_page_core PRIVATE SSE340_BUILDING SZSE344_DEPTH_SVML SZSE344_OPENING_PHASE SZSE344_OPENING_CANDIDATES)
target_link_libraries(sse340_page_core PRIVATE "${ARROW_LIBRARY}")

add_executable(sse340_page_probe page_cli.cpp)
target_link_libraries(sse340_page_probe PRIVATE sse340_page_core)
set_target_properties(sse340_page_probe PROPERTIES BUILD_RPATH_USE_ORIGIN ON INSTALL_RPATH "$ORIGIN")

require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp" 73d78155990732311a116bc04f7f64d874c0f3793172e9aab12a476cb3d15c2c)
require_sha("${SCIPY_LSAP_SOURCE}/rectangular_lsap.h" 12127316115bb13a2927e84f532d09428a86a5cbf8f41e9773f0c3e0e1293197)
require_sha("${SCIPY_LSAP_SOURCE}/LICENSE.txt" 221e59f5e910fd7f94e44f0dac77436a11338c285c6346232e4a850a50da0e94)
target_sources(sse340_page_core PRIVATE "${SCIPY_LSAP_SOURCE}/rectangular_lsap.cpp")

if(SSE340_BUILD_CONTRACT_FIXTURE)
    enable_testing()
    add_test(NAME sse340_stage2a_contract COMMAND "${CMAKE_COMMAND}"
        "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
        "-Dbuild_dir=${CMAKE_CURRENT_BINARY_DIR}" "-Dwindows_contract=${SSE340_WINDOWS_CONTRACT_ONLY}"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/stage2a_contract.cmake")
    add_test(NAME sse340_stage2b_contract COMMAND "${CMAKE_COMMAND}"
        "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
        "-Dbuild_dir=${CMAKE_CURRENT_BINARY_DIR}" "-Dwindows_contract=${SSE340_WINDOWS_CONTRACT_ONLY}"
        -P "${CMAKE_CURRENT_SOURCE_DIR}/stage2b_contract.cmake")
endif()

if(MSVC AND SSE340_WINDOWS_CONTRACT_ONLY)
    require_sha("${OPENBLAS_LIBRARY}" 63c857e738469261263c764a36be9436ebdeaa272e340a828f42047a97131080)
    get_filename_component(blas_filename "${OPENBLAS_LIBRARY}" NAME)
    set(blas_def "${CMAKE_CURRENT_BINARY_DIR}/numpy_openblas.def")
    set(blas_import "${CMAKE_CURRENT_BINARY_DIR}/numpy_openblas.lib")
    file(WRITE "${blas_def}" "LIBRARY ${blas_filename}\nEXPORTS\nscipy_cblas_ddot64_\n")
    execute_process(COMMAND "${CMAKE_AR}" /nologo "/def:${blas_def}" /machine:x64 "/out:${blas_import}"
        RESULT_VARIABLE import_result)
    if(NOT import_result EQUAL 0)
        message(FATAL_ERROR "Could not import the NumPy OpenBLAS dot product")
    endif()
    target_compile_definitions(sse340_page_core PRIVATE SSE340_CONTRACT_MATH NOMINMAX)
    target_compile_options(sse340_page_core PRIVATE /fp:strict /utf-8 /bigobj /FI"${CMAKE_CURRENT_SOURCE_DIR}/windows_contract_math.hpp")
    target_sources(sse340_page_core PRIVATE windows_contract_math.cpp)
    target_link_libraries(sse340_page_core PRIVATE "${blas_import}" bcrypt)
    if(SSE340_BUILD_CONTRACT_FIXTURE)
        # MSVC can compile the adapters. The unmodified common pair engine uses GNU int128.
        add_library(sse340_stage2c_compile OBJECT opening_candidates.cpp opening_f40.cpp opening_f40_matching.cpp)
        target_include_directories(sse340_stage2c_compile SYSTEM PRIVATE "${SCIPY_LSAP_SOURCE}")
        target_compile_definitions(sse340_stage2c_compile PRIVATE SSE340_STAGE2C SSE340_CONTRACT_MATH NOMINMAX
            SZSE344_DEPTH_SVML SZSE344_OPENING_PHASE SZSE344_OPENING_CANDIDATES)
        target_compile_options(sse340_stage2c_compile PRIVATE /fp:strict /utf-8 /bigobj /FI"${CMAKE_CURRENT_SOURCE_DIR}/windows_contract_math.hpp")
    endif()
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    enable_language(ASM)
    find_package(OpenSSL 3.0 REQUIRED COMPONENTS Crypto)
    find_package(Threads REQUIRED)
    require_sha("${SVML_SOURCE}/LICENSE" c17011467b4fe6e20fbfbeda4df09e58c2bca5480a063e55735a4000a379aad9)
    set(svml "${SVML_SOURCE}/linux/avx512")
    require_sha("${svml}/svml_z0_exp_d_ha.s" fd6538e25d5f689e34e35b136d3bda0d09b78142e468e15e6b895a889f5b0b60)
    require_sha("${svml}/svml_z0_exp2_d_ha.s" c7bee9116061694cc7b85ff6071333b3e36c9e25c6eb64ca9c6b54cbe2902022)
    require_sha("${svml}/svml_z0_expm1_d_ha.s" fbe1d10456ca98fd600203802c6eda843baf1d488bccb51378f8eb96399f06f3)
    require_sha("${svml}/svml_z0_log_d_ha.s" 24708becd6d7676ddc33c4030ed8a3bed86f82614a4eaf017f74017b3a3cc995)
    require_sha("${svml}/svml_z0_pow_d_ha.s" 24282a2d15f708249486a519a47e11a8d2696c14c6437115b0613e21cbf71e01)
    require_sha("${OPENBLAS_LIBRARY}" 05c9f9eb89ee68a4b9d673184fa91c99587e736392c0c2d49180a8aa5303d080)
    target_compile_definitions(sse340_page_core PRIVATE SSE340_STAGE2C)
    target_compile_definitions(sse340_page_probe PRIVATE SSE340_STAGE2C)
    target_sources(sse340_page_probe PRIVATE page_stock_stream.cpp)
    target_include_directories(sse340_page_probe SYSTEM PRIVATE "${ARROW_INCLUDE}")
    target_link_libraries(sse340_page_probe PRIVATE "${ARROW_LIBRARY}" "${OPENBLAS_LIBRARY}" Threads::Threads)
    if(SSE340_BUILD_CONTRACT_FIXTURE)
        add_executable(sse340_response_performance_test response_performance_test.cpp)
        target_link_libraries(sse340_response_performance_test PRIVATE sse340_page_core Threads::Threads)
        target_compile_options(sse340_response_performance_test PRIVATE -fno-fast-math -ffp-contract=off)
        add_test(NAME sse340_response_performance COMMAND sse340_response_performance_test)
        add_test(NAME sse340_response_heavy COMMAND sse340_response_performance_test heavy)
        add_test(NAME sse340_f41_reactive_rounding COMMAND sse340_response_performance_test f41)
        target_compile_definitions(sse340_contract_fixture PRIVATE SSE340_STAGE2D_FIXTURE)
        target_link_libraries(sse340_contract_fixture PRIVATE sse340_page_core)
        add_executable(sse340_stage2c_matching_check stage2c_matching_check.cpp)
        target_include_directories(sse340_stage2c_matching_check SYSTEM PRIVATE "${ARROW_INCLUDE}")
        target_link_libraries(sse340_stage2c_matching_check PRIVATE sse340_page_core "${ARROW_LIBRARY}")
        add_test(NAME sse340_stage2c_contract COMMAND "${CMAKE_COMMAND}"
            "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
            "-Dmatching_check=$<TARGET_FILE:sse340_stage2c_matching_check>"
            "-Dbuild_dir=${CMAKE_CURRENT_BINARY_DIR}" -P "${CMAKE_CURRENT_SOURCE_DIR}/stage2c_contract.cmake")
        add_executable(sse340_stage2d_contract_check stage2d_contract_check.cpp)
        target_include_directories(sse340_stage2d_contract_check SYSTEM PRIVATE "${ARROW_INCLUDE}" "${json}")
        target_link_libraries(sse340_stage2d_contract_check PRIVATE "${ARROW_LIBRARY}" OpenSSL::Crypto)
        set(sse_runtime "${CMAKE_CURRENT_SOURCE_DIR}/../../../../reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json")
        add_test(NAME sse340_stage2d_contract COMMAND "${CMAKE_COMMAND}"
            "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
            "-Dcontract_check=$<TARGET_FILE:sse340_stage2d_contract_check>" "-Druntime=${sse_runtime}"
            "-Dexpected=${CMAKE_CURRENT_SOURCE_DIR}/stage2d_expected.json" "-Dbuild_dir=${CMAKE_CURRENT_BINARY_DIR}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/stage2d_contract.cmake")
        add_executable(sse340_stage2_native_probes_check tests/stage2_native_probes_check.cpp)
        target_include_directories(sse340_stage2_native_probes_check SYSTEM PRIVATE "${ARROW_INCLUDE}")
        target_link_libraries(sse340_stage2_native_probes_check PRIVATE sse340_page_core "${ARROW_LIBRARY}" Threads::Threads)
        add_test(NAME sse340_stage2_native_probes COMMAND "${CMAKE_COMMAND}"
            "-Dprobe=$<TARGET_FILE:sse340_page_probe>" "-Dfixture=$<TARGET_FILE:sse340_contract_fixture>"
            "-Dcheck=$<TARGET_FILE:sse340_stage2_native_probes_check>" "-Druntime=${sse_runtime}"
            "-Dbuild_dir=${CMAKE_CURRENT_BINARY_DIR}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/stage2_native_probes_smoke.cmake")
        add_executable(sse340_stage4b_extreme_check stage4b_extreme_check.cpp)
        target_link_libraries(sse340_stage4b_extreme_check PRIVATE sse340_page_core Threads::Threads ${CMAKE_DL_LIBS})
        target_compile_options(sse340_stage4b_extreme_check PRIVATE
            -O3 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off)
        set(SSE340_STAGE4B_BASELINE_LIBRARY "" CACHE FILEPATH
            "Independent SSE340 library from Wave 4 commit 97b9493b1 (corrected F42 and F41 semantics)")
        if(SSE340_STAGE4B_BASELINE_LIBRARY)
            add_test(NAME sse340_stage4b_extreme COMMAND "${CMAKE_COMMAND}" -E env OPENBLAS_NUM_THREADS=1
                $<TARGET_FILE:sse340_stage4b_extreme_check> "${SSE340_STAGE4B_BASELINE_LIBRARY}" "${sse_runtime}" all)
            set_tests_properties(sse340_stage4b_extreme PROPERTIES TIMEOUT 600 RUN_SERIAL TRUE)
        endif()
    endif()
    target_sources(sse340_page_core PRIVATE opening_f40.cpp opening_f40_matching.cpp
        opening_runtime.cpp opening_scored_orders.cpp opening_attribution.cpp "${native}/pair_engine.cpp"
        "${svml}/svml_z0_exp_d_ha.s" "${svml}/svml_z0_exp2_d_ha.s"
        "${svml}/svml_z0_expm1_d_ha.s"
        "${svml}/svml_z0_log_d_ha.s" "${svml}/svml_z0_pow_d_ha.s")
    target_link_libraries(sse340_page_core PRIVATE "${OPENBLAS_LIBRARY}" OpenSSL::Crypto Threads::Threads)
    target_compile_options(sse340_page_core PRIVATE
        "$<$<COMPILE_LANGUAGE:CXX>:-O3;-Wall;-Wextra;-Werror;-fno-fast-math;-ffp-contract=off>")
    if(NOT SIRUI_BUILD_POLISH)
        target_compile_options(sse340_page_core PRIVATE
            "$<$<COMPILE_LANGUAGE:CXX>:-march=x86-64;-mtune=generic>")
    endif()
    if(SSE340_BUILD_DRIVER)
        include(driver.cmake)
    endif()
else()
    message(FATAL_ERROR "Use the frozen GNU/Linux build or explicitly select the Windows contract build")
endif()
