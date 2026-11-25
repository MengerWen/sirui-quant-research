# These signatures cover every field of the uncompressed Arrow audit, including
# floating-point bit patterns. The Windows CRT and Linux SVML have separate baselines.
set(codes 600000 600520 600580 600701 600702 600839 601069 601318)
if(windows_contract)
    set(expected
        bb3d353446bbd5117537f833637dbbf2c4ebf5d4628d09d22b5bb4b38c1a1f93
        2856356375689cda064cab2e7b4a24c747ce2d360b4bc7a56e6c924966acf24d
        dcad75ebca83fa21d1097ecef095a06312b15460356add8443c2c2f6da45b058
        ee68df808fe3996fe3ded2166a0155ced10ac2464df4063de3d433fe75aa8ed6
        90648d9e7a700e24f2ca4fc5c3b7ad4a6ee8910ced3a3bd4fdbf32a8eed183e9
        492d93920cf3340abcf9c6f75b8fdf00af3b983d65b6c715328100147647e99f
        4ff9c295179804125b446b1ca5dfa6145e36ccecf1b6f837d48b9facbed8455d
        e4a33509d9378159ed892a4a981b738a497f8a9492213440ba21bdf591606437)
else()
    set(expected
        19d89ac1aca881b4d68ea0a9b146957e6ff730bea417fa85958c82d8ba5ad5e7
        78f016b3b56d2e751fbb3f4175022f4d8ef99d5fc99ae85bf0d48a98f9160a0c
        2ecf410fee872e027a543e29465853269b0de0377361a2a4f01dfca2d4d21e41
        639be4c809e79091b0840611541f25bf57f93a24df305cec88c569cdfe7d58f7
        20eb03957f0b354cfbba509308c20755ac830631900c2a1e2432ed191aa89449
        6265f06ab277013d1de6535495288b15bd9cdc6084754e934f35aa20b306850c
        d4378a67dc9521d26dbf17acca052471f3f8f5e8d98e6a3cb3e23a31d90b263c
        1f0523a0861de21377d59856cedfcb4aa8a77ec5deb7e2dcccdb49ef54fbcedd)
endif()

string(RANDOM LENGTH 12 ALPHABET 0123456789abcdef run_id)
set(output "${build_dir}/stage2a-contract-${run_id}")
file(MAKE_DIRECTORY "${output}")
set(ENV{OPENBLAS_NUM_THREADS} 1)
execute_process(COMMAND "${fixture}" "${output}" --stage2a RESULT_VARIABLE status)
if(NOT status STREQUAL "0")
    message(FATAL_ERROR "Could not generate SHPAGES1 fixtures: ${status}")
endif()

foreach(code IN LISTS codes)
    foreach(mode contract contract-audit contract-stage2a contract-stage2a-audit)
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
        message(FATAL_ERROR "${code} Stage 2a audit differs: ${actual}, expected ${signature}. Output: ${result}")
    endif()
endforeach()
message(STATUS "8 fixtures, 32 native calls, all Stage 2a audit signatures matched")
