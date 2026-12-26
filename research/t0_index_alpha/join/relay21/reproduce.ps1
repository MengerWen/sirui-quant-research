param([Parameter(Mandatory)][string]$Task,[Parameter(Mandatory)][string]$Out,
      [string]$Python='D:/DevEnv/Miniconda3/python.exe')
$ErrorActionPreference='Stop'
$base=Join-Path (Split-Path $PSScriptRoot) 'outputs'
$env:PYTHONPATH=".;scripts;$base/locked;$base/w19-libs"
$env:GIT_NO_LAZY_FETCH='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:OPENBLAS_NUM_THREADS=$env:MKL_NUM_THREADS=$env:OMP_NUM_THREADS='1'
$launch=Join-Path $PSScriptRoot 'launch.py'
foreach ($phase in 'stage','gate','audit','resume') {
    if ($phase -eq 'gate'){
        $testdir=Join-Path $Out ('tests-'+[guid]::NewGuid().ToString('N').Substring(0,8))
        New-Item -ItemType Directory -Path $testdir|Out-Null
        & $Python -B -X utf8 scripts/run_windows_pytest.py --log "$testdir/pytest.log" --timeout 150 -- "$PSScriptRoot/test_entry.py" -p no:cacheprovider --import-mode=importlib -q -s --tb=short --basetemp "$testdir/tmp"
        if ($LASTEXITCODE){throw 'synthetic'}
        Get-Content "$testdir/pytest.log" -Tail 5
    }
    & $Python -B -P -X utf8 $launch $phase --out $Out --task $Task
    if ($LASTEXITCODE){throw $phase}
}
