---
name: toolsmith
description: Build small reusable tools instead of re-emitting throwaway bash or python scripts. Use this skill whenever a task involves parsing, scraping, converting, transforming, inspecting, batch-processing or verifying anything, whenever you are about to write a shell script or inline python for the second time, or whenever the user says "make a tool", "automate this", or complains about repetitive or redundant scripts. Also use it at the start of any multi-step build, even if the user never mentions tools.
---

# Toolsmith: make tools to make tools to make the thing

Writing the same script twice with a changed constant is waste. Build the tool once, test it, reuse it.
The helper is `scripts/toolsmith.py` (stdlib only). Below, `toolsmith` means `python <skill_dir>/scripts/toolsmith.py`.
Tools live in `./tools/<name>/` in the workspace. Set `TOOLSMITH_ROOT` to change the workspace.

## The loop (do these in order)

1. **Find before you write.** `toolsmith find <keywords>`. If a verified tool fits, use it: `toolsmith run <name> -- args`.
2. **Look before you build.** Never write a transformer against a structure you guessed. First make or use a *probe*
   (an observation tool) that prints the real shape of the input: `toolsmith probe <file|dir|->`.
   Write the real thing against what the probe showed, not what you assumed.
3. **Run ad-hoc commands through `toolsmith sh "<cmd>"`** (or `sh -` with the command on stdin).
   It runs the command and records its shape. On the second run of the same shape it prints a nudge.
   When you see the nudge, stop retyping it and promote it (step 4).
4. **Promote.** `toolsmith new <name> --desc "<one line>" --from-last` scaffolds `tools/<name>/` with
   `tool.py`, `tool.json`, and a selftest stub seeded with the repeated command as a comment.
   Turn constants into arguments. Write a real selftest on a tiny inline fixture.
5. **Verify.** `toolsmith check <name>`. A tool counts only after PASS. Unverified tools are drafts.
6. **Tools that make tools.** If you notice the *scaffolding* repeating (same arg parsing, same fixture setup,
   same file-format boilerplate across several tools), make a generator tool for that family
   (e.g. `new_parser_tool`) that calls `toolsmith new` and fills in the domain bits.
   Record dependencies with `--uses a,b` so the lineage is visible in `toolsmith list`.
7. **Assemble the thing from tools.** The final deliverable should be thin glue that calls tools.
   If the glue passes about 50 lines, a tool is missing. Extract it.

## Tool contract (every tool, no exceptions)

- Arguments in. **One JSON document on stdout.** Logs and prose go to stderr. Exit 0 means success.
- `--selftest` runs a built-in test on inline fixtures, needs no network and no outside files, and exits nonzero on failure.
- One job per tool. Compose with pipes or by calling other tools. No mega-tools with a mode flag per job.
- `tool.json` has an honest one-line description. `find` searches it, so write words a future you would search for.
- Prefer stable selectors (names, ids, roles, keys) over positions, offsets, coordinates, or line numbers.
  Layout-dependent logic breaks whenever the source changes. If you must use it, isolate it in one function
  and say so in the description.

## When NOT to build a tool

- First time doing something, or truly exploratory. Just run it (through `toolsmith sh` so it is counted).
- It is a one-liner you can't imagine needing again.
- Building it costs more than the repeats it would save. If you expect to run it twice total, just run it.

## Signs you are doing it wrong

- Pasting a heredoc script, changing one number or filename, pasting it again.
- Guessing a file or API structure instead of probing it.
- A tool that prints prose, needs interactive input, or has no selftest.
- A tool that duplicates an existing one. `new` refuses near-duplicates; extend the existing tool instead.
- Quietly leaving unverified tools lying around. Verify them or delete them.

## Housekeeping

- `toolsmith list` shows every tool and whether it is verified. `toolsmith ledger` shows repeated command shapes not yet promoted.
- When finishing or handing off, report: tools created, which are verified, and which ad-hoc shapes remain unpromoted.
- Pre-existing tools are the user's code. Don't rewrite them without being asked; add a new tool or extend with care.

See `references/patterns.md` for worked examples of the probe, extract, assemble pipeline.
