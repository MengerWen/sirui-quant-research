cmake_minimum_required(VERSION 3.16)
project(sirui_intraday_ml LANGUAGES CXX)

set(C1_LIGHTGBM_INCLUDE_DIR "" CACHE PATH "Optional include root containing LightGBM/c_api.h")
set(C1_LIGHTGBM_LIBRARY "" CACHE FILEPATH "Optional runtime library to exercise in CTest")
find_package(Threads REQUIRED)

add_library(c1_intraday_core STATIC
    panel.cpp evaluation.cpp adaboost.cpp lightgbm.cpp files.cpp ../adaboost_presort.cpp)
target_compile_features(c1_intraday_core PUBLIC cxx_std_17)
set_target_properties(c1_intraday_core PROPERTIES CXX_EXTENSIONS OFF)
target_link_libraries(c1_intraday_core PUBLIC Threads::Threads ${CMAKE_DL_LIBS})
if(C1_LIGHTGBM_INCLUDE_DIR)
    target_include_directories(c1_intraday_core PRIVATE "${C1_LIGHTGBM_INCLUDE_DIR}")
    target_compile_definitions(c1_intraday_core PRIVATE C1_LIGHTGBM_HEADER)
endif()

add_executable(intraday_ml main.cpp)
target_link_libraries(intraday_ml PRIVATE c1_intraday_core)
if(MINGW)
    target_link_options(intraday_ml PRIVATE -municode)
endif()

if(MSVC)
    target_compile_options(c1_intraday_core PRIVATE /W4 /fp:precise /utf-8)
    target_compile_options(intraday_ml PRIVATE /W4 /fp:precise /utf-8)
else()
    target_compile_options(c1_intraday_core PRIVATE -Wall -Wextra -Wpedantic -ffp-contract=off)
    target_compile_options(intraday_ml PRIVATE -Wall -Wextra -Wpedantic -ffp-contract=off)
endif()

include(CTest)
if(BUILD_TESTING)
    add_executable(intraday_ml_test selftest.cpp)
    target_link_libraries(intraday_ml_test PRIVATE c1_intraday_core)
    if(MINGW)
        target_link_options(intraday_ml_test PRIVATE -municode)
    endif()
    # Build only when regenerating the frozen Python oracle. The CLI never loads it.
    add_library(c1_ada_oracle SHARED EXCLUDE_FROM_ALL ../adaboost_presort.cpp)
    set_target_properties(c1_ada_oracle PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS ON)
    add_test(NAME c1_native_contract
        COMMAND "${CMAKE_COMMAND}"
            "-DENGINE=$<TARGET_FILE:intraday_ml>"
            "-DFIXTURES=$<TARGET_FILE:intraday_ml_test>"
            "-DROOT=${CMAKE_CURRENT_BINARY_DIR}/c1-regression"
            "-DLIGHTGBM=${C1_LIGHTGBM_LIBRARY}"
            "-DORACLE=${CMAKE_CURRENT_SOURCE_DIR}/reference_predictions.csv"
            "-DMETRICS=${CMAKE_CURRENT_SOURCE_DIR}/reference_metrics.csv"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/selftest.cmake")
endif()
