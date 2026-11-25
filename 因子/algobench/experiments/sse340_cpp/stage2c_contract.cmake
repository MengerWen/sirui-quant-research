set(codes 600000 600520 600580 600701 600702 600703 600704 600839 601069 601318)
# Debian 12 Arrow 25 audit streams signed after the complete Python 0-ULP comparison.
set(expected
    b4365c86c4898b911c09615a75a09138f4923e4678cd65fe007d858ae9572511
    57f04ab462ff36e5c6c5661f11fc6cd1a3f9f3184450fc49ab91d871b8daaaf7
    400b30befc3b4b5d319ceace5e622b010eb1af4ce8a7b839f6ace56d2d6b7e22
    50c946e63e7d320dd805dcc2b53b5a720b98dd221e0811ac6741da82754c29ef
    d74f570b8fc9dabade883ea0d5ffcb61e3955761ac659e91749b2c3c66c01690
    d0d0e9380ffe685636ebcbef9c9d3891f1f6b8044f6e3438c4bfa6935d949746
    42dcc6f4deb061c4b5158b845a9e3074c88615ceefe150acb3573ab934b741b1
    a7bad57d1cc7ac76ef18afde5c3fa3923c7c5d23c9234f33f84ba942b32af962
    7fc976fdbb18d2de39afee3138b0c4fbb73cbe6029cec60eff73d68b9d62ec11
    038425c1522ce134f83e48e450d56714ed02dd717d038795f3808711ef136397)
string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef run_id)
set(output "${build_dir}/stage2c-contract-${run_id}")
file(MAKE_DIRECTORY "${output}")
set(ENV{OPENBLAS_NUM_THREADS} 1)
execute_process(COMMAND "${fixture}" "${output}" --stage2c RESULT_VARIABLE status)
if(NOT status STREQUAL "0")
    message(FATAL_ERROR "Could not generate SHPAGES1 Stage 2c fixtures: ${status}")
endif()

foreach(code IN LISTS codes)
    foreach(mode contract-stage2c contract-stage2c-audit contract-stage2c-audit-parallel)
        execute_process(COMMAND "${probe}" "${mode}"
            INPUT_FILE "${output}/${code}.shpages" OUTPUT_FILE "${output}/${code}.${mode}.arrow"
            RESULT_VARIABLE status ERROR_VARIABLE diagnostic)
        if(NOT status STREQUAL "0")
            message(FATAL_ERROR "${code} ${mode} failed (${status}): ${diagnostic}")
        endif()
    endforeach()
    file(SHA256 "${output}/${code}.contract-stage2c-audit.arrow" serial)
    file(SHA256 "${output}/${code}.contract-stage2c-audit-parallel.arrow" parallel)
    list(FIND codes "${code}" index)
    list(GET expected ${index} signature)
    if(NOT serial STREQUAL signature)
        message(FATAL_ERROR "${code} Stage 2c audit differs: ${serial}, expected ${signature}")
    endif()
    if(NOT serial STREQUAL parallel)
        message(FATAL_ERROR "${code} Stage 2c serial/parallel audit differs: ${serial} / ${parallel}")
    endif()
endforeach()
execute_process(COMMAND "${matching_check}" "${output}/600704.shpages" RESULT_VARIABLE status)
if(NOT status STREQUAL "0")
    message(FATAL_ERROR "Stage 2c resource and large graph check failed: ${status}")
endif()
message(STATUS "10 fixtures, 30 native calls, all Stage 2c signatures and serial/parallel audit streams matched")
