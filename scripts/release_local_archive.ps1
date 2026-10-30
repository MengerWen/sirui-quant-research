param(
    [Parameter(Mandatory=$true)][string]$Manifest,
    [Parameter(Mandatory=$true)][string]$ExpectedManifestSha256,
    [Parameter(Mandatory=$true)][string]$ExpectedRoot,
    [string[]]$OnlyPath = @()
)
$ErrorActionPreference = 'Stop'
if ((Get-FileHash -LiteralPath $Manifest -Algorithm SHA256).Hash -ine $ExpectedManifestSha256) { throw 'Manifest identity differs' }
$record = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
$rootPath = [System.IO.Path]::GetFullPath($record.payload.root).TrimEnd('\')
if ($rootPath -ine [System.IO.Path]::GetFullPath($ExpectedRoot).TrimEnd('\')) { throw 'Source root differs' }
if ((Get-FileHash -LiteralPath $record.archive -Algorithm SHA256).Hash -ine $record.archive_sha256) { throw 'Verified archive changed' }
function Assert-Source($row) {
    if ($row.path -match '(^|[\\/])\.git([\\/]|$)' -or $row.path.Contains(':')) { throw 'Protected path' }
    $path = [System.IO.Path]::GetFullPath((Join-Path $rootPath $row.path))
    if (-not $path.StartsWith($rootPath + '\', [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Path outside source root' }
    $item = Get-Item -LiteralPath $path
    if ($item.PSIsContainer) { throw 'Source must be a regular file' }
    $current = $item
    while ($null -ne $current) {
        if (($current.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Reparse point in source path' }
        if ($current.FullName.TrimEnd('\') -ieq $rootPath) { break }
        $current = Get-Item -LiteralPath (Split-Path -LiteralPath $current.FullName)
    }
    if ($null -eq $current) { throw 'Source root not reached' }
    if ($item.Length -ne $row.bytes -or $item.LastWriteTimeUtc.Ticks -ne $row.mtime_utc_ticks) { throw 'Source metadata changed' }
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $row.sha256) { throw 'Source content changed' }
    return $path
}
$files = @($record.payload.files)
if ($OnlyPath.Count -gt 0) {
    $files = @($files | Where-Object { $OnlyPath -ccontains $_.path })
    if ($files.Count -ne $OnlyPath.Count) { throw 'Selected paths are missing or duplicated' }
}
# Check the complete selected batch, then recheck each source individually.
foreach ($row in $files) { $null = Assert-Source $row }
$removed = 0
$bytes = [long]0
$retained = @()
foreach ($row in $files) {
    try {
        $path = Assert-Source $row
        Remove-Item -LiteralPath $path -ErrorAction Stop
        if (Test-Path -LiteralPath $path) { throw 'Source still exists' }
        $removed++
        $bytes += $row.bytes
    } catch { $retained += @{path=$row.path; reason=$_.Exception.Message} }
}
@{removed_files=$removed; removed_logical_bytes=$bytes; retained=$retained} | ConvertTo-Json -Depth 5 -Compress
