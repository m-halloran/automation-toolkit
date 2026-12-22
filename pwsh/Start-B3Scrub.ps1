<#
.SYNOPSIS
    Scrubs every file under a target directory with b3sum, writing a manifest, with a progress bar.

.DESCRIPTION
    Recursively enumerates files under -Path and reads every one of them via b3sum.exe —
    a full-read pass ("scrub") that surfaces any block that's gone bad, the same
    principle as a ZFS/Btrfs scrub. Each file's hash is appended to -OutFile as
    "<hash>  <relative-path>", the format b3sum's own -c/--check mode expects. Paths in
    the manifest are relative to -Path, so running `b3sum -c <manifest>` from -Path later
    verifies correctly even if the tree gets moved to a different drive letter or host.

    b3sum has no built-in progress output, so this hashes one file at a time and drives
    a Write-Progress bar off cumulative bytes processed vs total bytes discovered
    (more representative of time remaining than a plain file count, since file sizes
    vary a lot). This pass only establishes the baseline manifest: checking against it
    later with b3sum -c is what catches damage. An existing manifest is therefore never
    overwritten, because a second pass over damaged files would record the damage as good.

    $RECYCLE.BIN\S-1-5-18 and System Volume Information are skipped by default — both
    are SYSTEM-owned reserved folders present on every NTFS drive root and denied even
    to an admin account without extra elevation, so scrubbing a whole drive letter would
    otherwise always die on them. Pass -IncludeSystemFolders to attempt them anyway. Any
    other access-denied path encountered during enumeration is skipped and counted,
    not fatal.

.EXAMPLE
    pwsh -NoProfile -File "D:\code\pwsh\Start-B3Scrub.ps1" -Path "G:\r_arc\d_m2_pro"

.EXAMPLE
    pwsh -NoProfile -File "D:\code\pwsh\Start-B3Scrub.ps1" -Path "G:\r_arc\d_m2_pro" -OutFile "D:\code\var\stash\r2-b3-scrub\d_m2_pro.b3.manifest"
#>
# Backs `r2 b3-scrub`.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Path,
    [string]$OutFile,
    [switch]$IncludeSystemFolders
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
    throw "Path not found or not a directory: $Path"
}
$resolved = Resolve-Path -LiteralPath $Path

if (-not $OutFile) {
    $OutFile = Join-Path $resolved.Path 'b3-scrub.manifest'
}
$outFileFull = [System.IO.Path]::GetFullPath($OutFile)
if (Test-Path -LiteralPath $outFileFull) {
    throw "Manifest already exists: $outFileFull. Check against it with b3sum -c, or move it before recording a new baseline."
}

$b3sum = Get-Command b3sum.exe -ErrorAction SilentlyContinue
if (-not $b3sum) { $b3sum = Get-Command b3sum -ErrorAction SilentlyContinue }
if (-not $b3sum) {
    throw "b3sum not found on PATH."
}

Write-Verbose "Enumerating files under $resolved ..."
$gciErr = $null
$files = Get-ChildItem -LiteralPath $resolved.Path -File -Recurse -Force -ErrorAction SilentlyContinue -ErrorVariable gciErr |
    Where-Object {
        $_.FullName -ne $outFileFull -and
        ($IncludeSystemFolders -or (
            $_.FullName -notmatch '\\\$RECYCLE\.BIN\\' -and
            $_.FullName -notmatch '\\System Volume Information\\'
        ))
    }

if ($gciErr) {
    Write-Warning "$($gciErr.Count) path(s) were inaccessible and skipped while enumerating (e.g. `$RECYCLE.BIN, System Volume Information — normal on a Windows drive root without elevation)."
}

if (-not $files) {
    Write-Warning "No files found under $resolved."
    exit 0
}

$totalBytes = ($files | Measure-Object -Property Length -Sum).Sum
$totalCount = $files.Count
$doneBytes  = 0L
$doneCount  = 0
$failed     = @()

$sw = [System.Diagnostics.Stopwatch]::StartNew()

Push-Location $resolved.Path
try {
    foreach ($file in $files) {
        $rel = $file.FullName.Substring($resolved.Path.Length).TrimStart('\', '/')
        $doneCount++

        $percent = if ($totalBytes -gt 0) {
            [math]::Min(100, [int](($doneBytes / $totalBytes) * 100))
        } else {
            [int](($doneCount / $totalCount) * 100)
        }

        $elapsed = $sw.Elapsed
        $rate = if ($elapsed.TotalSeconds -gt 0) { $doneBytes / $elapsed.TotalSeconds } else { 0 }
        $etaText = if ($rate -gt 0) {
            $remaining = [TimeSpan]::FromSeconds(($totalBytes - $doneBytes) / $rate)
            "{0:hh\:mm\:ss} left" -f $remaining
        } else {
            "estimating..."
        }

        Write-Progress -Activity "Scrubbing with b3sum" `
            -Status "[$doneCount/$totalCount] $rel — $etaText" `
            -PercentComplete $percent

        try {
            $line = & $b3sum.Source -- $rel 2>&1
            if ($LASTEXITCODE -ne 0) {
                throw "b3sum exited $LASTEXITCODE : $line"
            }
            Add-Content -LiteralPath $outFileFull -Value $line -Encoding utf8
        }
        catch {
            Write-Warning "Failed: $rel - $_"
            $failed += $rel
        }

        $doneBytes += $file.Length
    }
}
finally {
    Pop-Location
    Write-Progress -Activity "Scrubbing with b3sum" -Completed
}

$sw.Stop()
Write-Host "Scrubbed $($doneCount - $failed.Count)/$totalCount files in $($sw.Elapsed.ToString('hh\:mm\:ss')) -> $outFileFull"

if ($failed.Count -gt 0) {
    Write-Warning "$($failed.Count) file(s) failed to hash:"
    $failed | ForEach-Object { Write-Warning "  $_" }
    exit 1
}
exit 0
