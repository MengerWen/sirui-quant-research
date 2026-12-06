# Every run has separate outputs so a failed run remains inspectable.
string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef id)
set(run "${ROOT}/${id}")

function(expect status)
    execute_process(COMMAND ${ARGN} RESULT_VARIABLE code OUTPUT_VARIABLE out ERROR_VARIABLE err)
    message(STATUS "${out}${err}")
    if(NOT code STREQUAL "${status}")
        message(FATAL_ERROR "expected exit ${status}, got ${code}; fixtures ${run}")
    endif()
    set(last_error "${err}" PARENT_SCOPE)
endfunction()

expect(0 "${FIXTURES}" generate "${run}")
set(common --labels "${run}/labels.csv" --from 2024-02-01 --through 2024-03-04
    --rounds 8 --threads 1 --half-life 8 --date-weight-alpha 0.5
    --evaluate-asof 2024-03-04T18:00:00)
set(panel330 --width 330 --contract "${run}/contract330.csv"
    --source "old_factor_bank=${run}/old_factor_bank330.csv"
    --source "cancel_phase_buy=${run}/cancel_phase_buy330.csv"
    --source "cancel_phase_sell=${run}/cancel_phase_sell330.csv"
    --source "depth_match=${run}/depth_match330.csv")
set(ada --backend ada --ada-seed 42 --ada-depth 2 --ada-learning-rate 0.2)
expect(0 "${ENGINE}" ${common} ${panel330} ${ada} --output "${run}/ada")
expect(75 "${ENGINE}" ${common} ${panel330} ${ada} --ada-max-new-rounds 3 --output "${run}/resumed")
if(EXISTS "${run}/resumed/audit.json")
    message(FATAL_ERROR "paused Ada run published completion")
endif()
file(MAKE_DIRECTORY "${run}/mismatch" "${run}/corrupt")
file(COPY "${run}/resumed/2024-02.ada" DESTINATION "${run}/mismatch")
file(COPY "${run}/resumed/2024-02.ada" DESTINATION "${run}/corrupt")
file(APPEND "${run}/corrupt/2024-02.ada" "x")
expect(1 "${ENGINE}" ${common} ${panel330} --backend ada --ada-seed 43
    --ada-depth 2 --ada-learning-rate 0.2 --resume --output "${run}/mismatch")
if(NOT last_error MATCHES "training identity differs")
    message(FATAL_ERROR "mismatched training identity was not identified")
endif()
expect(1 "${ENGINE}" ${common} ${panel330} ${ada} --resume --output "${run}/corrupt")
if(NOT last_error MATCHES "checksum differs")
    message(FATAL_ERROR "corrupt checkpoint was not identified")
endif()
expect(0 "${ENGINE}" ${common} ${panel330} ${ada} --resume --output "${run}/resumed")
foreach(artifact predictions.csv 2024-02.ada 2024-03.ada)
    expect(0 "${CMAKE_COMMAND}" -E compare_files "${run}/ada/${artifact}" "${run}/resumed/${artifact}")
endforeach()

# Both market widths use an explicitly ordered prepared panel and matching keys.
foreach(width 340 344)
    expect(0 "${ENGINE}" ${common} --width "${width}" --contract "${run}/contract${width}.csv"
        --source "panel=${run}/panel${width}.csv" ${ada} --output "${run}/width${width}")
endforeach()
expect(1 "${ENGINE}" ${common} --width 340 --contract "${run}/contract340.csv"
    --source "panel=${run}/panel344.csv" ${ada} --output "${run}/width-mismatch")
if(NOT last_error MATCHES "ordered factor columns differ")
    message(FATAL_ERROR "ordered contract mismatch was not identified")
endif()

expect(0 "${FIXTURES}" compare "${run}" "${ORACLE}" "${METRICS}" ada)
if(LIGHTGBM)
    set(lgbm --backend lightgbm --lightgbm-library "${LIGHTGBM}" --param num_leaves=7
        --param max_depth=3 --param min_data_in_leaf=3 --param learning_rate=0.12
        --param seed=17 --param data_random_seed=23 --param feature_fraction_seed=29 --param bagging_seed=31)
    expect(0 "${ENGINE}" ${common} ${panel330} ${lgbm} --output "${run}/lgbm-regression")
    expect(0 "${ENGINE}" ${common} ${panel330} ${lgbm} --target relevance --side short
        --output "${run}/lgbm-short")
    expect(0 "${ENGINE}" ${common} ${panel330} ${lgbm} --fold-workers 2 --output "${run}/lgbm-parallel")
    expect(0 "${ENGINE}" ${common} ${panel330} ${lgbm} --target relevance --side short
        --fold-workers 2 --output "${run}/lgbm-short-parallel")
    foreach(artifact predictions.csv 2024-02.lgbm 2024-03.lgbm)
        expect(0 "${CMAKE_COMMAND}" -E compare_files "${run}/lgbm-regression/${artifact}" "${run}/lgbm-parallel/${artifact}")
        expect(0 "${CMAKE_COMMAND}" -E compare_files "${run}/lgbm-short/${artifact}" "${run}/lgbm-short-parallel/${artifact}")
    endforeach()
    expect(1 "${ENGINE}" ${common} ${panel330} ${ada} --fold-workers 2 --output "${run}/invalid-parallel")
    expect(0 "${FIXTURES}" compare "${run}" "${ORACLE}" "${METRICS}" lgbm-regression)
    expect(0 "${FIXTURES}" compare "${run}" "${ORACLE}" "${METRICS}" lgbm-short)
else()
    message(STATUS "Set C1_LIGHTGBM_LIBRARY to also test the official LightGBM C API.")
endif()
message(STATUS "C1 regression fixtures: ${run}")
