# Missing tools
Before writing a new tool, resolve it in this order. Stop at the first rung that works.
1. Already installed? Run `command -v <name>`. Do not trust your own belief that
   a tool exists — verify with `command -v`.
2. Installable via pip? `pip install --user <name>`. Installs to ~/.local/bin.
3. Static binary from a project you can name? State the URL, wait for user
   confirmation, download to ~/.local/bin, chmod +x, verify with `<name> --help`.
4. A JSON API you can curl? Write a 10-line shell script wrapping it.
5. Write it yourself, test it, and record it in tools.md.

Never write a tool for something rung 1-4 already solves. If you're about to
write code, first say out loud which rungs you ruled out and why.
