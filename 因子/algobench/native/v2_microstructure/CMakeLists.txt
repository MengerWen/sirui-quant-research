cmake_minimum_required(VERSION 3.20)
project(stage2c_microstructure LANGUAGES CXX)

include(CTest)
set(CMAKE_INTERPROCEDURAL_OPTIMIZATION OFF)
set(CMAKE_CXX_EXTENSIONS OFF)

function(stage2c_flags target)
    target_compile_features(${target} PUBLIC cxx_std_20)
    set_target_properties(${target} PROPERTIES INTERPROCEDURAL_OPTIMIZATION_RELEASE OFF)
    if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
        target_compile_options(${target} PRIVATE -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off
            -fno-lto -fno-profile-generate -fno-profile-use
            $<$<CONFIG:Release>:-O3> -march=x86-64 -mtune=generic)
        target_link_options(${target} PRIVATE -fno-lto -fno-profile-generate -fno-profile-use)
    elseif(MSVC)
        target_compile_options(${target} PRIVATE /W4 /fp:strict)
    endif()
endfunction()

add_library(v2_microstructure SHARED probes.cpp)
set_target_properties(v2_microstructure PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS ON)
target_include_directories(v2_microstructure PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
stage2c_flags(v2_microstructure)

add_executable(stage2c_probe cli.cpp)
target_link_libraries(stage2c_probe PRIVATE v2_microstructure)
stage2c_flags(stage2c_probe)

add_executable(stage2c_benchmark benchmark.cpp)
target_link_libraries(stage2c_benchmark PRIVATE v2_microstructure)
stage2c_flags(stage2c_benchmark)

if(BUILD_TESTING)
    find_package(Threads REQUIRED)
    add_executable(stage2c_contract probes_test.cpp)
    target_link_libraries(stage2c_contract PRIVATE v2_microstructure Threads::Threads)
    stage2c_flags(stage2c_contract)
    foreach(scenario symmetry fifo quotes cutoff zero lunch future parallel invalid)
        add_test(NAME stage2c_${scenario} COMMAND stage2c_contract ${scenario})
    endforeach()
    add_test(NAME stage2c_cli_smoke
        COMMAND ${CMAKE_COMMAND} -DPROBE_PATH=$<TARGET_FILE:stage2c_probe> -P ${CMAKE_CURRENT_SOURCE_DIR}/smoke.cmake)
endif()
