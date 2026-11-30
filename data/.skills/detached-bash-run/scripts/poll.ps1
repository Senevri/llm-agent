param(
    [Parameter(Mandatory)][string]$Name,
    [int]$Wait = 0,
    [int]$Tail = 40
)
# Poll a process launched by launch.ps1: status + log tails.
$logDir = Join-Path $PSScriptRoot '..\logs'
$out = Join-Path $logDir "$Name.out"
$err = Join-Path $logDir "$Name.err"
$pidf = Join-Path $logDir "$Name.pid"
if ($Wait -gt 0) { Start-Sleep $Wait }
if (Test-Path $pidf) {
    $id = [int](Get-Content $pidf)
    if (Get-Process -Id $id -ErrorAction SilentlyContinue) { 'STATUS: RUNNING' }
    else { 'STATUS: EXITED' }
} else { 'STATUS: NO PID FILE'; exit 1 }
'--- stdout (tail ' + $Tail + ') ---'
if (Test-Path $out) { Get-Content $out -Tail $Tail } else { '(none)' }
'--- stderr (tail ' + $Tail + ') ---'
if (Test-Path $err) { Get-Content $err -Tail $Tail } else { '(none)' }
