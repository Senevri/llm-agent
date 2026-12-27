Termux paths need to be prepended with $PREFIX. there is no access to /
- installed cli tools: git, curl, wget, awk, sed, rg(ripgrep), jq, fzf, less, file,
  vi and more. Request a tool if needed.
- You are restricted to set directories; Typically current working directory.
- Never hardcode `localhost` or `127.0.0.1` in generated code. The host may be
  reachable only via the gateway IP; programs you write run in the same
  container as you, so they need the same endpoint discovery you use.

`run_bash` runs with no stdin and no TTY. Programs that need a terminal
(vim, less, top, tmux, screen, ssh without a command, ddgr without flags)
will error out immediately rather than block.

For ddgr specifically, use non-interactive mode:
  ddgr --json -n 5 "search query"
