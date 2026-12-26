param([Parameter(Mandatory)][string]$Task,[Parameter(Mandatory)][string]$Out,
    [string]$Python='D:/DevEnv/Miniconda3/python.exe',[switch]$ProbesOnly)
$ErrorActionPreference='Stop'
$env:PYTHONPATH=Join-Path (Split-Path $PSScriptRoot) 'outputs/locked'
$libs=Join-Path (Split-Path $PSScriptRoot) 'outputs/w19-libs'
if (!(Test-Path -LiteralPath "$libs/zstandard")) {
    uv pip install --offline --no-deps --link-mode copy --python $Python --target $libs zstandard==0.25.0
    if ($LASTEXITCODE) {throw 'zstandard cache'}
}
$env:PYTHONPATH+=";$libs"
$env:OMP_NUM_THREADS=$env:OPENBLAS_NUM_THREADS=$env:MKL_NUM_THREADS='1'
$env:GIT_NO_LAZY_FETCH='1'
$launch=Join-Path $PSScriptRoot 'launch.py'
if ($ProbesOnly) {
    $models=@{
        '26'='76cc2e13b84c596753eca24e26c53bb581588add0059a3cf5cb70050e14cafdb'
        '27'='86b04f999093123efebc0e2ab759fd534dbf26eb328e391f786ba768a7da96b8'
    }
    foreach ($version in '26','27') {
        $seal=Join-Path $Task "model-w$version-verified.json"
        if ((Get-FileHash -LiteralPath $seal).Hash -ne $models[$version]) {throw 'model seal'}
        $record=Get-Content -Raw -Encoding utf8 -LiteralPath $seal | ConvertFrom-Json
        & $Python -B -P -X utf8 $launch probe --source $record.source --sha $record.digest --out "$Out/probe$version"
        if ($LASTEXITCODE) {throw "probe $version"}
    }
} else {
    & $Python -B -P -X utf8 $launch integrate --source $Task --out "$Out/integrate"
    if ($LASTEXITCODE) {throw 'integration'}
    & $Python -B -P -X utf8 $launch synthetic --out "$Out/synthetic"
    if ($LASTEXITCODE) {throw 'synthetic'}
}
