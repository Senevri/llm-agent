param([switch]$Kill)
$procs = Get-CimInstance Win32_Process -Filter "Name like '%python%' Or Name like '%cmd%'" |
    Where-Object { $_.CommandLine -match 'fake_backend|test_chat_proxy' }
if (-not $procs) { 'no zombie test processes'; exit 0 }
foreach ($p in $procs) {
    '{0}  {1}' -f $p.ProcessId, $p.CommandLine
    if ($Kill) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
}
if ($Kill) { 'killed.' }
