$root = 'C:\Users\Esa\tekele\llm-rpg-utils'
Set-Location $root
& "$root\.skills\detached-bash-run\scripts\launch.ps1" `
    -Name proxytest `
    -FilePath "$root\.venv-chat\Scripts\python.exe" `
    -ArgumentList '-u', 'tests/test_chat_proxy_local.py' `
    -WorkingDir $root
& "$root\.skills\detached-bash-run\scripts\poll.ps1" -Name proxytest -Wait 8 -Tail 15
