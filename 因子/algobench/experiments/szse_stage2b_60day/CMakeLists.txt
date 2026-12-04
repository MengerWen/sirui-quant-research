cmake_minimum_required(VERSION 3.20)
project(szse_stage2b_60day LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
get_filename_component(REPO "${CMAKE_CURRENT_SOURCE_DIR}/../../../.." ABSOLUTE)
add_subdirectory("${REPO}/lv2_snapshot_workspace/native/doris_stream" doris)

add_executable(stage2b_clock_audit clock_audit.cpp)
target_link_libraries(stage2b_clock_audit PRIVATE sirui::doris_stream)
