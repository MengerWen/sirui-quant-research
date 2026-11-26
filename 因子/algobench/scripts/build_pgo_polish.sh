#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: build_pgo_polish.sh NEW_BUILD_ROOT off|default|pgo-lto [CMake -D options...]

Set SIRUI_ARROW_ROOT, ARROW_INCLUDE, ARROW_LIBRARY, POCKETFFT_SOURCE,
SVML_SOURCE, OPENBLAS_LIBRARY and SCIPY_LSAP_SOURCE to local SDK paths.
Set SIRUI_POLISH_BASELINE_SOURCE to a verified source archive of 97b9493b1,
or use a Git checkout that already has that commit and all its objects.
A previously built reference can be reused via SIRUI_POLISH_BASELINE_LIBRARY.
The script runs offline fixtures. DORIS_STREAM_BUILD_LIVE=ON additionally
compiles and links the locally installed MySQL transport.
EOF
}

if [[ ${1:-} == --help ]]; then
    usage
    exit
fi
if (( $# < 2 )); then
    usage >&2
    exit 2
fi

out=$(realpath -m -- "$1")
mode=$2
shift 2
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)
bench="$repo/因子/algobench"
baseline_commit=97b9493b1f95c1420e97330d5c5e129ad08130d5
for arg; do
    if [[ $arg != -D* ]]; then
        printf 'Expected a CMake -D option: %s\n' "$arg" >&2
        exit 2
    fi
done
common_options=("$@")
cmake=$(realpath -- "$(command -v cmake)")
ctest=$(realpath -- "$(command -v ctest)")
ldd=$(realpath -- "$(command -v ldd)")
readelf=$(realpath -- "$(command -v readelf)")
jobs=${SIRUI_POLISH_JOBS:-2}
lto_jobs=${SIRUI_POLISH_LTO_JOBS:-auto}
live=${DORIS_STREAM_BUILD_LIVE:-OFF}
enabled=ON lto=OFF
case "$mode" in
    off) enabled=OFF ;;
    default) ;;
    pgo-lto) lto=ON ;;
    *) usage >&2; exit 2 ;;
esac
if [[ ! $jobs =~ ^([1-9]|1[0-6])$ || ( $live != ON && $live != OFF ) ]]; then
    printf 'Expected SIRUI_POLISH_JOBS in 1..16 and DORIS_STREAM_BUILD_LIVE ON or OFF.\n' >&2
    exit 2
fi

sdk=(
    "-DSIRUI_ARROW_ROOT=${SIRUI_ARROW_ROOT:?local Arrow SDK root}"
    "-DDORIS_ARROW_SDK=$SIRUI_ARROW_ROOT"
    "-DARROW_INCLUDE=${ARROW_INCLUDE:?local Arrow headers}"
    "-DARROW_LIBRARY=${ARROW_LIBRARY:?local Arrow shared library}"
    "-DPOCKETFFT_SOURCE=${POCKETFFT_SOURCE:?frozen PocketFFT sources}"
    "-DSVML_SOURCE=${SVML_SOURCE:?frozen NumPy SVML sources}"
    "-DOPENBLAS_LIBRARY=${OPENBLAS_LIBRARY:?frozen ILP64 OpenBLAS}"
    "-DSCIPY_LSAP_SOURCE=${SCIPY_LSAP_SOURCE:?frozen SciPy LSAP sources}"
)
if [[ $out == "$repo" || $out == "$repo/"* ]]; then
    printf 'Choose a build root outside the source checkout.\n' >&2
    exit 2
fi
mkdir -p -- "$(dirname -- "$out")"
mkdir -- "$out" # A fresh root prevents reuse of stale profiles or verification results.
mkdir -- "$out/tmp"
export TMPDIR="$out/tmp"

configure() {
    local source=$1 build=$2
    shift 2
    "$cmake" -S "$source" -B "$build" "${sdk[@]}" "${common_options[@]}" \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON "$@"
}

build() {
    "$cmake" --build "$1" --parallel "$jobs" "${@:2}"
}

if [[ -n ${SIRUI_POLISH_BASELINE_LIBRARY:-} ]]; then
    baseline=$(realpath -e -- "$SIRUI_POLISH_BASELINE_LIBRARY")
else
    baseline_source=${SIRUI_POLISH_BASELINE_SOURCE:-"$out/frozen-source"}
    if [[ -z ${SIRUI_POLISH_BASELINE_SOURCE:-} ]]; then
        mkdir -- "$baseline_source"
        GIT_ALLOW_PROTOCOL= GIT_NO_LAZY_FETCH=1 git -C "$repo" archive "$baseline_commit" -- \
            因子/algobench/experiments/sse340_cpp 因子/algobench/experiments/szse344_cpp \
            因子/algobench/native third_party | tar -x -C "$baseline_source"
    fi
    frozen_log="$out/frozen.log"
    printf 'Building the independent Stage 4B reference in %s\n' "$out/frozen"
    (
        configure "$baseline_source/因子/algobench/experiments/sse340_cpp" "$out/frozen" \
            -DSSE340_BUILD_DRIVER=OFF -DSSE340_BUILD_CONTRACT_FIXTURE=OFF
        build "$out/frozen" --target sse340_page_core
    ) >"$frozen_log" 2>&1 || { tail -60 "$frozen_log" >&2; exit 1; }
    baseline="$out/frozen/libsse340_page_core.so"
fi
sha256sum "$baseline" >"$out/frozen-library.sha256"

components=(track sse340 sse-calibration szse-calibration szse-driver doris opening publication)
configure_component() {
    local component=$1 phase=$2 source options=()
    case "$component" in
        track) source="$bench/experiments/szse344_cpp"; options=(-DBUILD_TESTING=ON) ;;
        sse340)
            source="$bench/experiments/sse340_cpp"
            options=(-DSSE340_BUILD_DRIVER=ON -DSSE340_BUILD_CONTRACT_FIXTURE=ON)
            ;;
        sse-calibration) source="$bench/native/sse_calibration_cpp"; options=(-DSSE_CALIBRATION_TESTS=ON -DBUILD_TESTING=OFF) ;;
        szse-calibration)
            source="$bench/native/szse_calibration_cpp"
            options=(-DSZSE_CALIBRATION_TESTS=ON -DSZSE_CALIBRATION_TRACK_S=ON -DBUILD_TESTING=OFF)
            ;;
        szse-driver)
            source="$bench/experiments/szse344_cpp_driver"
            options=(-DBUILD_TESTING=ON -DB2_TEST_PATH=/nonexistent
                "-DB2_REAL_CORE=$out/track/libszse344_page_core.so"
                "-DB2_REAL_PROBE=$out/track/szse344_page_probe")
            ;;
        doris) source="$repo/lv2_snapshot_workspace/native/doris_stream"; options=(-DBUILD_TESTING=ON) ;;
        opening) source="$bench/native/opening_cpp"; options=(-DBUILD_TESTING=ON) ;;
        publication) source="$bench/native/object_publication"; options=(-DBUILD_TESTING=ON -DSIRUI_TEST_PATH=/nonexistent) ;;
    esac
    configure "$source" "$out/$component" "${options[@]}" \
        "-DSSE340_STAGE4B_BASELINE_LIBRARY=$baseline" "-DDORIS_STREAM_BUILD_LIVE=$live" \
        "-DSIRUI_BUILD_POLISH=$enabled" -DSIRUI_BUILD_POLISH_ISA=generic \
        "-DSIRUI_BUILD_POLISH_LTO=$lto" "-DSIRUI_BUILD_POLISH_LTO_JOBS=$lto_jobs" \
        "-DSIRUI_BUILD_POLISH_PGO=$phase" "-DSIRUI_BUILD_POLISH_PROFILE_DIR=$out/profiles/$component"
    build "$out/$component"
}

build_phase() {
    local component phase=$1 log
    for component in "${components[@]}"; do
        log="$out/$component-$phase-build.log"
        printf 'Building %s (%s)\n' "$component" "$phase"
        (
            # Cache hits would have to restore the compiler's profile-dependent output too.
            if [[ $phase != off ]]; then export CCACHE_DISABLE=1; fi
            configure_component "$component" "$phase"
        ) >"$log" 2>&1 || { tail -80 "$log" >&2; return 1; }
    done
}

test_phase() {
    local component phase=$1 log selection=()
    if [[ $phase == generate ]]; then
        # Atomic instrumentation makes these stress suites unsuitable as training.
        # The frozen panels, calibration fixtures and offline driver chains still run.
        selection=(-E '^(sse340_stage4b_extreme|sse_calibration_graph_admission)$')
    fi
    for component in "${components[@]}"; do
        log="$out/$component-$phase-ctest.log"
        printf 'Testing %s (%s) with empty PATH\n' "$component" "$phase"
        /usr/bin/env -i PATH=/nonexistent OPENBLAS_NUM_THREADS=1 TMPDIR="$TMPDIR" \
            "$ctest" --test-dir "$out/$component" --no-tests=error "${selection[@]}" -V --output-on-failure \
            >"$log" 2>&1 || { tail -90 "$log" >&2; return 1; }
        grep 'tests passed' "$log"
    done
}

if [[ $mode == pgo-lto ]]; then
    build_phase generate
    test_phase generate
    for component in "${components[@]}"; do
        if [[ -z $(find "$out/profiles/$component" -name '*.gcda' -size +0c -print -quit) ]]; then
            printf 'No profile written for %s\n' "$component" >&2
            exit 1
        fi
    done
    build_phase use
    test_phase use
else
    build_phase off
    test_phase off
fi

audit_elf() {
    local binary dynamic deps count=0
    while IFS= read -r -d '' binary; do
        dynamic=$("$readelf" -d "$binary" 2>/dev/null) || continue
        [[ $dynamic == *'(NEEDED)'* ]] || continue
        deps=$(/usr/bin/env -i PATH=/usr/bin:/bin "$ldd" -r "$binary") || return 1
        printf '%s\n%s\n' "$binary" "$deps"
        if [[ $deps == *libpython* || $deps == *'not found'* || $deps == *'undefined symbol'* ]]; then
            printf 'Unexpected ELF dependency in %s\n' "$binary" >&2
            return 1
        fi
        (( count += 1 ))
    done < <(find "$baseline" "${components[@]/#/$out/}" -type f \
        \( -perm /111 -o -name '*.so' -o -name '*.so.*' \) -print0)
    (( count > 0 )) || return 1
    printf '%d dynamic ELF files checked.\n' "$count"
}
audit_elf >"$out/elf.log"
tail -1 "$out/elf.log"
printf 'Build and bundled offline tests completed under %s\n' "$out"
