# An installed C++ SDK is preferred. Split SDK distributions can supply their
# include/ and library directories directly without locating a Python runtime.
set(SIRUI_ARROW_ROOT "" CACHE PATH "Arrow C++ SDK root (include/ and lib/ or libraries at root)")
if(SIRUI_ARROW_ROOT)
    find_path(SIRUI_ARROW_INCLUDE arrow/api.h PATHS "${SIRUI_ARROW_ROOT}/include" NO_DEFAULT_PATH REQUIRED)
    foreach(component IN ITEMS arrow arrow_compute parquet)
        find_library(SIRUI_${component}_LIBRARY NAMES "${component}"
            PATHS "${SIRUI_ARROW_ROOT}/lib" "${SIRUI_ARROW_ROOT}" NO_DEFAULT_PATH REQUIRED)
    endforeach()
    add_library(research_arrow INTERFACE)
    target_include_directories(research_arrow SYSTEM INTERFACE "${SIRUI_ARROW_INCLUDE}")
    target_link_libraries(research_arrow INTERFACE
        "${SIRUI_parquet_LIBRARY}" "${SIRUI_arrow_compute_LIBRARY}" "${SIRUI_arrow_LIBRARY}")
else()
    find_package(Arrow CONFIG REQUIRED)
    find_package(ArrowCompute CONFIG REQUIRED)
    find_package(Parquet CONFIG REQUIRED)
    add_library(research_arrow INTERFACE)
    target_link_libraries(research_arrow INTERFACE
        Parquet::parquet_shared ArrowCompute::arrow_compute_shared Arrow::arrow_shared)
endif()
