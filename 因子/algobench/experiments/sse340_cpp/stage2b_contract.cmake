# Normal mode is smoke-tested and the full signed audit stream proves that
# candidate, winner, score, coverage and inherited fields remain byte stable.
set(codes 600000 600520 600580 600701 600702 600703 600839 601069 601318)
if(windows_contract)
    set(expected
        247a57325f695bb96c9f7f3d9137d533ef6e1699dd0f9ff199ba20aaec43ebe0
        f45fb8fc7bd8a3f7ad9efc3989c5ac77c8c76efee087e9e8e50a1bcd3f0fba9e
        759326a771ff654f548f5e529cb98168349c15824a03bf0a5540ce35d3ce0096
        0583de02afe364fdd70038b04d283eb262cd6c6ecf630f01cfecbd3495d990a8
        aeb041fb27d5385e37b939a5c237da14d8579af6b0866e744a282326a2e3f242
        18af57ace168aafc8b3658700e2bc91ee19f90a7058c975b0b0fb9b4faa367c7
        5cf179aef4aa24883df5d0c6704cb38f3e182461065aae323b6564bb5920e8c1
        ae67babebf87524f26bf8f9f912b32f32486fb8d85ad02922156bba3e56f6278
        b7bdde72f5f013b15002aeb92968df49a60b5f7744668aeb77c341f691439d21)
else()
    set(expected
        12b5a36613f5429fa49241cc296b91da69b793bac6ca1f18e877c86b8dc6d8e0
        12c04632a0f11b2f0a4191452c619ddf3573c91b3235a2ad64ceec2170816b4e
        723327fc29de9e774ba51a1fcd2ebe2c4b3f5311346a38a6adc818cadaa83c53
        892de455976f7a62d226109fdf3ee5c1451c18f863f7fd303c7300f3257b6974
        c435d29452877dd205ae51d11b2b7dd555fb35fc9a27419939da9f5f33988b2a
        99daa2208e309c01377061f384d9d374c64ee2e0ba4f3bf0f258bc128bba7a49
        69bb7b6f06bec320efac4d78d3f48aaab728db32d4dc091d50d508d6e2660f2d
        22a5196268275df2b95c0c041bda6113f8ff2f6453926bcb17978f1cf6312791
        add2ac1f526d2643a0385da699f888bde6e292df94d1c11535369aef2bd61cd0)
endif()

string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef run_id)
set(output "${build_dir}/stage2b-contract-${run_id}")
file(MAKE_DIRECTORY "${output}")
set(ENV{OPENBLAS_NUM_THREADS} 1)
execute_process(COMMAND "${fixture}" "${output}" --stage2b RESULT_VARIABLE status)
if(NOT status STREQUAL "0")
    message(FATAL_ERROR "Could not generate SHPAGES1 Stage 2b fixtures: ${status}")
endif()

foreach(code IN LISTS codes)
    foreach(mode contract-stage2b contract-stage2b-audit)
        set(result "${output}/${code}.${mode}.arrow")
        execute_process(COMMAND "${probe}" "${mode}"
            INPUT_FILE "${output}/${code}.shpages" OUTPUT_FILE "${result}"
            RESULT_VARIABLE status ERROR_VARIABLE diagnostic)
        if(NOT status STREQUAL "0")
            message(FATAL_ERROR "${code} ${mode} failed (${status}): ${diagnostic}")
        endif()
    endforeach()
    file(SHA256 "${result}" actual)
    list(FIND codes "${code}" index)
    list(GET expected ${index} signature)
    if(NOT actual STREQUAL signature)
        message(FATAL_ERROR "${code} Stage 2b audit differs: ${actual}, expected ${signature}. Output: ${result}")
    endif()
endforeach()
message(STATUS "9 fixtures, 18 native calls, all Stage 2b audit signatures matched")
