param(
    [Parameter(Mandatory=$true)][string]$Work,
    [string]$Runtime = 'E:/MG/_TaskRuntime/sirui',
    [string]$Python = 'D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe',
    [ValidateRange(1,16)][int]$Workers = 16,
    [string]$Scores,
    [string]$MorningParquet,
    [string]$CloseParquet
)
$ErrorActionPreference = 'Stop'
$distro = 'sirui-dev-debian12'
$utf8 = [Text.UTF8Encoding]::new($false)
$old = "$Runtime/active/stage1a-concentration-parity-20261204"
$projection = "$Runtime/master-plan-ops/phase2-axis1-plateau/daily-projections"

function ToWsl([string]$Path) {
    $abs = [IO.Path]::GetFullPath($Path)
    if ($abs -notmatch '^([A-Za-z]):\\(.+)$') { throw "Expected a drive-qualified path: $abs" }
    return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + $Matches[2].Replace('\','/')
}

function Checked([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Exit code $LASTEXITCODE" }
}

function Pinned([string]$Path, [string]$Hash) {
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Hash) {
        throw "SHA-256 mismatch: $Path"
    }
}

if ($MorningParquet -xor $CloseParquet) { throw 'Pass both score Parquets.' }
if ($Scores -and $MorningParquet) { throw 'Pass either one keyed score table or two score Parquets.' }
if ($Scores) { $Scores = (Resolve-Path -LiteralPath $Scores).Path }
$workPath = [IO.Path]::GetFullPath($Work)
if ($workPath -notmatch '^D:\\DevCache\\tmp\\sirui\\[^\\]+(?:\\[^\\]+)*$') {
    throw 'Work must be under D:/DevCache/tmp/sirui.'
}
if (Test-Path -LiteralPath $workPath) { throw "Choose a fresh task directory: $workPath" }
$wall = [Diagnostics.Stopwatch]::StartNew()
$prep = [Diagnostics.Stopwatch]::StartNew()
$savedBlas = $env:OPENBLAS_NUM_THREADS
$savedOmp = $env:OMP_NUM_THREADS
New-Item -ItemType Directory -Path $workPath,"$workPath/source" | Out-Null
$u = ToWsl $workPath
$p = ToWsl $projection
try {
    $env:OPENBLAS_NUM_THREADS = 1
    $env:OMP_NUM_THREADS = 1
    Pinned "$old/stage1a_ledger.cpp" '0dad966a612662632302a1ffa684e1b31e3bf70057aa34fc4a94b15478035c04'
    Pinned "$old/stage1a_inputs.hpp" '95e49596524bdbb8fa3f8bc15db11772e34fbbd202850737261769ed6711f80f'
    Pinned "$old/prepare_baskets.py" 'e4202ecd5c0a5c556e186ffc8143fca8cafcb07ca818adbdec776033d9d154e0'
    Copy-Item -LiteralPath "$old/stage1a_ledger.cpp","$old/stage1a_inputs.hpp",
                       "$PSScriptRoot/execution.hpp","$PSScriptRoot/evaluation.hpp" -Destination "$workPath/source"
    Checked { git -C "$workPath/source" apply --unidiff-zero --whitespace=error "$PSScriptRoot/stage1a.patch" }
    Checked { & $Python -I -B -X utf8 "$PSScriptRoot/prepare.py" $workPath $Runtime }
    Checked { & $Python -I -B -X utf8 "$old/prepare_baskets.py" $workPath }
    $n = (Get-Content -LiteralPath "$workPath/codes.txt").Count
    $scoreArg = '-'
    if ($MorningParquet) {
        $Scores = "$workPath/scores.tsv"
        Checked { & $Python -I -B -X utf8 "$PSScriptRoot/prepare.py" scores $workPath $MorningParquet $CloseParquet $Scores }
    }
    if ($Scores) { $scoreArg = ToWsl $Scores }
    $prep.Stop()
    $fixed = [Collections.Generic.List[string]]::new()
    $masks = if ($Scores) { @(15) } else { @(0..15) }
    foreach ($mask in $masks) {
        foreach ($rate in @('0','.015')) {
            $label = if ($rate -eq '0') { 'zero' } else { 'yield' }
            foreach ($weight in @(95,98)) {
                foreach ($channel in @(0,1)) {
                    $window = @('morning','close')[$channel]
                    foreach ($high in @(1,0)) {
                        $scope = @('inside','market_high')[$high]
                        $fixed.Add("m$($mask)_$($weight)_$($label)_$($window)_$scope 0 $channel 0 0 0 .$weight 0 1 .10 0 0 0 0 0 0 5 $high $mask $rate")
                    }
                }
            }
            $fixed.Add("passive_$($mask)_$label 0 0 0 0 1 .95 0 1 .10 0 0 0 0 0 0 5 1 $mask $rate")
        }
    }
    [IO.File]::WriteAllText("$workPath/clean.cfg", ($fixed -join "`n") + "`n", $utf8)
    Checked { wsl -d $distro --exec /usr/bin/env "TMPDIR=$u" /usr/bin/g++ -std=c++20 -O2 -pthread "$u/source/stage1a_ledger.cpp" -o "$u/t5-ledger" }
    Checked { wsl -d $distro --exec /usr/bin/env -i PATH=/nonexistent "$u/t5-ledger" --self-test }
    if (!$Scores) {
        Checked { & $Python -I -B -X utf8 "$PSScriptRoot/verify.py" stage $workPath $Runtime }
        Checked { wsl -d $distro --exec /usr/bin/env "TMPDIR=$u" /usr/bin/g++ -std=c++20 -O2 -pthread "$u/source/w1.cpp" -o "$u/w1-ledger" }
        Checked { wsl -d $distro --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/w1.resource" "$u/w1-ledger" $p "$u/calendar.txt" "$u/w1.cfg" "$u/w1.csv" $n 4 --w1 "$u/codes.txt" "$u/aligned" "$u/w1-period.csv" }
        Checked { wsl -d $distro --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/legacy.resource" "$u/t5-ledger" $p "$u/calendar.txt" "$u/grid.cfg" "$u/legacy-w1.csv" $n 8 --stage1a "$u/codes.txt" "$u/aligned" "$u/legacy.csv" "$u/basket-input.bin" }
        Checked { & $Python -I -B -X utf8 "$PSScriptRoot/verify.py" verify $workPath $Runtime }
    }
    Checked { wsl -d $distro --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/clean.resource" "$u/t5-ledger" $p "$u/calendar.txt" "$u/clean.cfg" "$u/clean.json" $n $Workers --stage1a "$u/codes.txt" "$u/aligned" "$u/clean.csv" "$u/basket-input.bin" --t5 "$u/support" $scoreArg }
    if (!$Scores) { Checked { & $Python -I -B -X utf8 "$PSScriptRoot/verify.py" clean $workPath } }
    $audit = [ordered]@{ prep_seconds=$prep.Elapsed.TotalSeconds; end_to_end_seconds=$wall.Elapsed.TotalSeconds; workers=$Workers }
    [IO.File]::WriteAllText("$workPath/run.json", ($audit | ConvertTo-Json), $utf8)
} finally {
    $env:OPENBLAS_NUM_THREADS = $savedBlas
    $env:OMP_NUM_THREADS = $savedOmp
}
