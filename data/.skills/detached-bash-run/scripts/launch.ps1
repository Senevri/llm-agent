param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$FilePath,
    [string[]]$ArgumentList = @(),
    [string]$WorkingDir = ".",
    [hashtable]$Environment = @{}
)
# Launch a command fully detached, capturing stdout/stderr to log files.
# Returns immediately. Usage (from repo root or anywhere):
#   pwsh -NoProfile -File launch.ps1 -Name mytest -FilePath python.exe -ArgumentList '-u','x.py' -WorkingDir tests
$ErrorActionPreference = 'Stop'
$logDir = Join-Path $PSScriptRoot '..\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$out = Join-Path $logDir "$Name.out"
$err = Join-Path $logDir "$Name.err"
$pidf = Join-Path $logDir "$Name.pid"
Remove-Item -ErrorAction SilentlyContinue $out, $err

# env vars set only for this child process
foreach ($k in $Environment.Keys) { Set-Item -Path "Env:$k" -Value $Environment[$k] }

$root = (Get-Location).Path
if (-not [System.IO.Path]::IsPathRooted($FilePath)) {
    $FilePath = [System.IO.Path]::GetFullPath((Join-Path $root $FilePath))
}
$wd = if ([System.IO.Path]::IsPathRooted($WorkingDir)) { $WorkingDir }
       else { [System.IO.Path]::GetFullPath((Join-Path $root $WorkingDir)) }

$p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList `
    -WorkingDirectory $wd `
    -RedirectStandardOutput $out -RedirectStandardError $err `
    -PassThru -WindowStyle Hidden
$p.Id | Out-File -Encoding ascii $pidf
Write-Output ("PID=" + $p.Id + " OUT=" + $out)
