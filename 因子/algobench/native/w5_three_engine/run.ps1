param(
    [Parameter(Mandatory=$true)][string]$Work,
    [Parameter(Mandatory=$true)][string]$Out,
    [string]$Runtime='E:/MG/_TaskRuntime/sirui',
    [string]$Python='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
)
$ErrorActionPreference='Stop'
$work=[IO.Path]::GetFullPath($Work)
$out=[IO.Path]::GetFullPath($Out)
if($work -notmatch '^D:\\DevCache\\tmp\\sirui\\[^\\]+$'){throw 'Use a private D task scratch directory'}
if($out -notmatch '^E:\\MG\\_TaskRuntime\\sirui\\active\\[^\\]+$'){throw 'Use a fresh E runtime task directory'}
if((Test-Path -LiteralPath $work) -or (Test-Path -LiteralPath $out)){throw 'Choose fresh paths'}
function Checked([scriptblock]$Command){& $Command;if($LASTEXITCODE -ne 0){throw "Exit $LASTEXITCODE"}}
function ToWsl([string]$Path){
    $a=[IO.Path]::GetFullPath($Path)
    if($a -notmatch '^([A-Z]):\\(.+)$'){throw 'drive-qualified paths only'}
    return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace([char]92,[char]47)
}
$parent=Split-Path $PSScriptRoot -Parent
$old="$Runtime/active/stage1a-concentration-parity-20261204"
$projection="$Runtime/master-plan-ops/phase2-axis1-plateau/daily-projections"
$utf8=[Text.UTF8Encoding]::new($false)
$env:OPENBLAS_NUM_THREADS=1;$env:OMP_NUM_THREADS=1
New-Item -ItemType Directory -Path $work,"$work/source","$work/w1_three_engine","$work/w5_three_engine",$out|Out-Null
if((Get-FileHash -LiteralPath "$old/stage1a_ledger.cpp").Hash -ne '0dad966a612662632302a1ffa684e1b31e3bf70057aa34fc4a94b15478035c04'){throw 'Stage ledger SHA'}
if((Get-FileHash -LiteralPath "$old/stage1a_inputs.hpp").Hash -ne '95e49596524bdbb8fa3f8bc15db11772e34fbbd202850737261769ed6711f80f'){throw 'Stage input SHA'}
Checked {& $Python -I -B -X utf8 "$PSScriptRoot/freeze.py" $Runtime $out}
Copy-Item -LiteralPath "$old/stage1a_ledger.cpp","$old/stage1a_inputs.hpp","$parent/t5_clean_ledger/execution.hpp","$parent/t5_clean_ledger/evaluation.hpp" -Destination "$work/source"
Checked {git -C "$work/source" apply --unidiff-zero --whitespace=error "$parent/t5_clean_ledger/stage1a.patch"}
$src=git show bdcb8a04c9a55bd396b5072469f02fd3ad90b85f:因子/algobench/native/n1_clean_arch/prepare.py
if($LASTEXITCODE -ne 0){throw 'N1 source pin'}
[IO.File]::WriteAllText("$work/n1_prepare.py",(($src -join [char]10)+[char]10),$utf8)
Checked {& $Python -I -B -X utf8 "$parent/t5_clean_ledger/prepare.py" $work $Runtime}
Checked {& $Python -I -B -X utf8 "$parent/w1_three_engine/prepare.py" $work $Runtime}
Checked {& $Python -I -B -X utf8 "$PSScriptRoot/prepare.py" $Runtime $work $out}
Checked {& $Python -I -B -X utf8 -c "import json,pathlib,sys; d=json.loads(pathlib.Path(sys.argv[1]).read_bytes()); out=[]; kinds={'equal':0,'K300':1,'K500':2,'K500_hit300':3}; scores={('morning','E0'):0,('close','E0'):1,('morning','E2'):2,('close','E1'):3}; [out.append(' '.join(map(str,[a['name'],int(a['scope']=='SZ'),int(a['channel']=='close'),scores[a['channel'],a['signal']],kinds[a['base']],a['stock_fraction'],a['smart_share'],a['top_pct']]))) for a in d['arms']]; pathlib.Path(sys.argv[2]).write_text(chr(10).join(out)+chr(10),encoding='ascii')" "$out/trial_design.json" "$work/w5.cfg"}
Copy-Item -LiteralPath "$parent/w1_three_engine/sim.cpp","$parent/w1_three_engine/panel.hpp" -Destination "$work/w1_three_engine"
Copy-Item -LiteralPath "$PSScriptRoot/sim.cpp" -Destination "$work/w5_three_engine"
$u=ToWsl $work;$proj=ToWsl $projection
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env "TMPDIR=$u" /usr/bin/g++ -std=c++20 -O2 -pthread "-I$u/source" "$u/w5_three_engine/sim.cpp" -o "$u/w5-ledger"}
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/smoke.resource" "$u/w5-ledger" $proj $u "$u/w5.cfg" "$u/smoke.csv" 8 smoke}
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/sim.resource" "$u/w5-ledger" $proj $u "$u/w5.cfg" "$u/daily.csv" 8}
Checked {wsl -d sirui-dev-debian12 --exec /usr/bin/env -i PATH=/nonexistent /usr/bin/time -v -o "$u/sim-audit.resource" "$u/w5-ledger" $proj $u "$u/w5.cfg" "$u/daily2.csv" 8}
Checked {& $Python -I -B -X utf8 "$PSScriptRoot/summarize.py" $Runtime $work $out}
Checked {& $Python -I -B -X utf8 "$PSScriptRoot/verify.py" $out $Runtime}
Copy-Item -LiteralPath "$work/w1-inputs.json","$work/sources.json","$work/w5.cfg","$work/smoke.resource","$work/sim.resource","$work/sim-audit.resource" -Destination $out
