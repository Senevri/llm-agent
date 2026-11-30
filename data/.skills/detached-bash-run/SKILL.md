---
name: detached-bash-run
description: >
  Run shell commands that may hang, prompt for input, or take a long time
  without wedging the agent. Use this before any run_bash call that could
  block: servers, tests that call input(), interactive UIs, or pipelines
  like `cmd 2>&1 | tail` that buffer until exit. run_bash executes in the
  SAME process as the agent, so a non-returning command freezes everything
  and there is nothing to observe mid-run. Launch detached with pwsh +
  Start-Process writing to log files, then poll the logs with separate
  short calls.
metadata:
  author: llm-rpg-utils
  version: "1.0"
---

# Detached run + log polling

## Why
`run_bash` runs synchronously inside the agent process. If the command
blocks ( waits on stdin, a hung server, an unflushed pipe), the tool call
itself appears to hang forever and no output is observable until it exits.

Rule: **never run a possibly-blocking command inline.** Detach it, log it,
poll it.

## Pattern
1. Start the work with `scripts/launch.ps1` (returns immediately, prints PID,
   writes `logs/<name>.out` / `.err`).
2. Check progress with `scripts/poll.ps1` in a SEPARATE call: prints
   RUNNING/EXITED plus log tails. Sleep in the poll call, not in the launcher.
3. Read full logs with normal file tools when you need more context.

```
pwsh -NoProfile -File .skills/detached-bash-run/scripts/launch.ps1 ^
  -Name mytest -WorkingDir tests -FilePath ..\\.venv-chat\\Scripts\\python.exe ^
  -ArgumentList '-u','test_chat_proxy_local.py'

pwsh -NoProfile -File .skills/detached-bash-run/scripts/poll.ps1 -Name mytest -Wait 8
```

## Pitfalls learned the hard way
- **Use `pwsh`, not `powershell`.** Windows PowerShell 5.1 chokes/gets
  mangled through the bash->cmd shim (variables eaten, output split).
- **Bare `&` does not detach** under `cmd`; it is a command separator. Use
  `Start-Process` (the bundled launcher does this).
- **No TTY for detached children**: if the child prompts with `input()` it
  waits forever. Export a CI/non-interactive env var (or pass a flag) in
  the launcher, e.g. `-Environment @{AUTO_INTERCEPT='1'}`.
- **`| tail` lies**: pipes flush only when the source exits; a hung command
  shows zero output and looks like an eternal hang. Redirect to files instead.
- **Orphan cleanup**: detached children (fake backends, servers) survive
  when the parent dies. Check between runs:
  `pwsh -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name like '%python%'\" | Select ProcessId,CommandLine"`
  and kill leftovers (they also squat ports — see `netstat -ano | findstr :PORT`).
- **Tool timeout != failure**: if a call times out, the process may still be
  running happily; just re-poll the logs.
