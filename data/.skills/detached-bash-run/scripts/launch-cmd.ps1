param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$Command,
    [string]$WorkingDir = "."
)
# Run $Command detached via `cmd /c`, capturing stdout/stderr to log files.
# Pass the whole shell line as ONE quoted argument; this wrapper shields it
# from bash backslash-mangling. Env vars for non-interactive mode go inline:
#   launch-cmd.ps1 -Name t -Command "set AUTO_INTERCEPT=1 && python tests\x.py"
$ErrorActionPreference = 'Stop'
$logDir = Join-Path $PSScriptRoot '..\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$out  = Join-Path $logDir "$Name.out"
$err  = Join-Path $logDir "$Name.err"
$pidf = Join-Path $logDir "$Name.pid"
Remove-Item -ErrorAction SilentlyContinue $out, $err

$root = (Get-Location).Path
$wd = if ([System.IO.Path]::IsPathRooted($WorkingDir)) { $WorkingDir }
       else { [System.IO.Path]::GetFullPath((Join-Path $root $WorkingDir)) }

# Redirects live inside the quoted cmd line so Start-Process needs none.
$p = Start-Process -FilePath cmd.exe -ArgumentList '/c', ($Command + ' > "' + $out + '" 2> "' + $err + '"') `
    -WorkingDirectory $wd -PassThru -WindowStyle Hidden
$p.Id | Out-File -Encoding ascii $pidf
Write-Output ("PID=" + $p.Id + " OUT=" + $out)
