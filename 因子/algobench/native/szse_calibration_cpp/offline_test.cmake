set(CASE_DIR "${SOURCE_DIR}/fixtures")
string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef suffix)
set(work "${WORK_DIR}/offline-${suffix}")
set(OUTPUT_DIR "${work}/objects")
file(MAKE_DIRECTORY "${work}/tmp")
configure_file("${CASE_DIR}/job.json.in" "${work}/job.json" @ONLY)

function(run_isolated)
    execute_process(COMMAND "${CMAKE_COMMAND}" -E env
        "PATH=/nonexistent" "TMPDIR=${work}/tmp" "TMP=${work}/tmp" "TEMP=${work}/tmp"
        "SIRUI_SCRATCH_ROOT=${work}/tmp" "SIRUI_OUTPUT_ROOT=${work}/tmp"
        "SIRUI_GUARD_RUNTIME_ROOT=${work}/tmp"
        ${ARGN} RESULT_VARIABLE status)
    if(NOT status EQUAL 0)
        message(FATAL_ERROR "Calibration contract check exited with ${status}")
    endif()
endfunction()

run_isolated("${CLI}" run "${work}/job.json")
run_isolated("${CLI}" verify "${OUTPUT_DIR}")
run_isolated("${REFERENCE_TEST}" "${CASE_DIR}/oracle.json" "${OUTPUT_DIR}")
run_isolated("${GUARD}" run --name b3-offline --dry-run -- "${CLI}" run "${work}/job.json")

file(COPY "${OUTPUT_DIR}" DESTINATION "${work}/tamper")
file(APPEND "${work}/tamper/objects/runtime.json" " ")
execute_process(COMMAND "${CMAKE_COMMAND}" -E env "PATH=/nonexistent"
    "TMPDIR=${work}/tmp" "TMP=${work}/tmp" "TEMP=${work}/tmp"
    "${CLI}" verify "${work}/tamper/objects" RESULT_VARIABLE status ERROR_VARIABLE failure)
if(NOT status EQUAL 1 OR NOT failure MATCHES "readback identity differs: runtime.json")
    message(FATAL_ERROR "Modified runtime bytes did not fail the independent readback: ${failure}")
endif()
