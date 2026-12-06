param(
    [Parameter(Mandatory=$true)][string]$Work,
    [Parameter(Mandatory=$true)][string]$Out,
    [string]$Runtime='E:/MG/_TaskRuntime/sirui',
    [string]$Python='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe',
    [switch]$BaselineScores,
    [switch]$RequireWarmup
)
$ErrorActionPreference='Stop'
$work=[IO.Path]::GetFullPath($Work);$out=[IO.Path]::GetFullPath($Out)
if($work -notmatch '^D:\\DevCache\\tmp\\sirui\\[^\\]+$' -or $out -notmatch '^E:\\MG\\_TaskRuntime\\sirui\\active\\[^\\]+$'){throw 'Use distinct private D and E task directories'}
if((Test-Path -LiteralPath $work) -or ((Test-Path -LiteralPath $out) -and (Get-ChildItem -LiteralPath $out -Force | Select-Object -First 1))){throw 'Choose fresh work and empty output paths'}
function Checked([scriptblock]$Command){& $Command;if($LASTEXITCODE -ne 0){throw "Exit $LASTEXITCODE"}}
function ToWsl([string]$p){$a=[IO.Path]::GetFullPath($p);if($a -notmatch '^([A-Z]):\\(.+)$'){throw 'drive path required'};'/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace([char]92,[char]47)}
$parent=Split-Path $PSScriptRoot -Parent
$old="$Runtime/active/stage1a-concentration-parity-20261204"
New-Item -ItemType Directory -Path $work,"$work/source","$work/w1_three_engine","$work/w5_three_engine","$work/d5_twoway_ledger"|Out-Null
if(!(Test-Path -LiteralPath $out)){New-Item -ItemType Directory -Path $out|Out-Null}
if((Get-FileHash -LiteralPath "$old/stage1a_ledger.cpp").Hash -ne '0dad966a612662632302a1ffa684e1b31e3bf70057aa34fc4a94b15478035c04'){throw 'Stage ledger SHA'}
if((Get-FileHash -LiteralPath "$old/stage1a_inputs.hpp").Hash -ne '95e49596524bdbb8fa3f8bc15db11772e34fbbd202850737261769ed6711f80f'){throw 'Stage inputs SHA'}
Copy-Item -LiteralPath "$old/stage1a_ledger.cpp","$old/stage1a_inputs.hpp","$parent/t5_clean_ledger/execution.hpp","$parent/t5_clean_ledger/evaluation.hpp" -Destination "$work/source"
Checked {git -C "$work/source" apply --unidiff-zero --whitespace=error "$parent/t5_clean_ledger/stage1a.patch"}
$factor=(Get-Item -LiteralPath (Split-Path (Split-Path $parent -Parent) -Parent)).Name
$src=git show "bdcb8a04c9a55bd396b5072469f02fd3ad90b85f:${factor}/algobench/native/n1_clean_arch/prepare.py"
if($LASTEXITCODE -ne 0){throw 'N1 source pin'}
[IO.File]::WriteAllText("$work/n1_prepare.py",(($src -join [char]10)+[char]10),[Text.UTF8Encoding]::new($false))
$env:OPENBLAS_NUM_THREADS='1';$env:OMP_NUM_THREADS='1';$env:TMP=$work;$env:TEMP=$work
Checked {& $Python -I -B -X utf8 -c "import runpy,pathlib,sys; runpy.run_path(sys.argv[1])['prepare'](pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3]),max_date='2025-09-30',require_warmup=sys.argv[4]=='True')" "$parent/t5_clean_ledger/prepare.py" $work $Runtime ([string][bool]$RequireWarmup)}
Checked {& $Python -I -B -X utf8 "$parent/w1_three_engine/prepare.py" $work $Runtime 2025-09-30}
if($BaselineScores){Checked {& $Python -I -B -X utf8 "$PSScriptRoot/prepare_scores.py" baseline $Runtime $work $out --max-date 2025-09-30}}
Copy-Item -LiteralPath "$parent/w1_three_engine/sim.cpp","$parent/w1_three_engine/panel.hpp" -Destination "$work/w1_three_engine"
Copy-Item -LiteralPath "$parent/w5_three_engine/sim.cpp" -Destination "$work/w5_three_engine"
Copy-Item -LiteralPath "$PSScriptRoot/sim.cpp","$PSScriptRoot/verify.py" -Destination "$work/d5_twoway_ledger"
$u=ToWsl $work
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env "TMPDIR=$u" /usr/bin/g++ -std=c++20 -O2 -pthread "-I$u/source" "$u/d5_twoway_ledger/sim.cpp" -o "$u/d5-ledger"}
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env -i PATH=/nonexistent "$u/d5-ledger" --selftest}
Copy-Item -LiteralPath "$work/calendar.txt","$work/w1-inputs.json","$work/sources.json","$PSScriptRoot/score-input-contract.json" -Destination $out
